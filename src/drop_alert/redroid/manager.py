"""Redroid lifecycle with an explicit, enforced no-display policy.

Only Docker or Podman is used, and only for Redroid.  Every container is created
with hard CPU/memory limits, an ephemeral ADB port bound to loopback, and a CPU
SwiftShader renderer.  No ``--gpus``, ``--device /dev/dri``, GPU passthrough, or
display adapter is ever added.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Callable

from ..errors import DropAlertError, ErrorCode
from ..models import AppSpec
from ..preflight import PreflightChecker, local_runner

CommandRunner = Callable[[Sequence[str], int], tuple[int, str, str]]


def local_command_runner(argv: Sequence[str], timeout: int = 60) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, "", str(exc)


class DisplayForbidden(RuntimeError):
    def __init__(self, detail: str = "") -> None:
        super().__init__(
            "A VGA, GPU, or display device is present; Drop-Alert refuses to run on this host."
            + (f" {detail}" if detail else "")
        )


def assert_headless(runner: PreflightChecker | None = None) -> None:
    """Hard runtime gate called before every container start."""
    checker = runner or PreflightChecker(local_runner)
    result = checker.check_no_display_device()
    desktop = checker.check_no_desktop()
    if not result.ok:
        raise DisplayForbidden(result.detail)
    if not desktop.ok:
        raise DisplayForbidden(desktop.detail)


class RedroidManager:
    def __init__(
        self,
        runtime: str = "docker",
        image: str = "redroid/redroid:11.0.0-latest",
        adb_host: str = "127.0.0.1",
        adb_base_port: int = 5555,
        state_dir: str = "/var/lib/drop-alert",
        runner: CommandRunner = local_command_runner,
        display_check: Callable[[], None] = assert_headless,
    ) -> None:
        if runtime not in {"docker", "podman"}:
            raise ValueError("runtime must be docker or podman")
        self.runtime = runtime
        self.image = image
        self.adb_host = adb_host
        self.adb_base_port = adb_base_port
        self.state_dir = Path(state_dir)
        self.run = runner
        self._display_check = display_check
        self._ports: dict[str, int] = {}
        self._next_port = adb_base_port

    @staticmethod
    def container_name(app_id: str) -> str:
        return "drop-alert-redroid-" + "".join(c if c.isalnum() else "-" for c in app_id)

    def _command(self, argv: Sequence[str], timeout: int = 60) -> tuple[int, str, str]:
        result = self.run(argv, timeout)
        return result

    def _port_for(self, app_id: str) -> int:
        if app_id not in self._ports:
            port = self._next_port
            self._next_port += 1
            self._ports[app_id] = port
        return self._ports[app_id]

    def data_dir(self, app_id: str) -> Path:
        """Host bind-mount directory that holds one application's Android data.

        Per-app state lives on the host (not a named volume) so it survives
        container recreation, can be backed up, and is inspectable by the
        operator.  The id is sanitised so it is always a safe single path
        component.
        """
        safe = "".join(c if (c.isalnum() or c in "-_.") else "-" for c in app_id)
        if safe in {"", ".", ".."}:
            raise ValueError("app_id must not be empty or '.'/'..'")
        return self.state_dir / safe

    def build_run_command(self, app: AppSpec) -> list[str]:
        """Build the command.  Kept pure so it can be unit tested exactly."""
        name = self.container_name(app.app_id)
        port = self._port_for(app.app_id)
        volume = f"{self.data_dir(app.app_id)}:/data"
        # Hard ceiling: one container may never exceed 1.5 vCPU / 1536 MB.
        cpu_limit = min(float(app.cpu_limit), 1.5)
        memory_mb = min(int(app.memory_mb), 1536)
        cmd = [
            self.runtime,
            "run",
            "-d",
            "--name",
            name,
            "--label",
            "drop-alert.managed=true",
            "--label",
            f"drop-alert.application={app.app_id}",
            "--cpus",
            f"{cpu_limit:.2f}",
            "--memory",
            f"{memory_mb}m",
            "--memory-swap",
            f"{memory_mb}m",
            "--pids-limit",
            "512",
            "--security-opt",
            "seccomp=unconfined",
            "--cap-add",
            "SYS_ADMIN",
            "--cap-add",
            "SYS_MODULE",
            "--cap-add",
            "NET_ADMIN",
            "-v",
            volume,
            "-p",
            f"127.0.0.1:{port}:5555",
            "-e",
            "androidboot.redroid_gpu_mode=swiftshader",
            "-e",
            "androidboot.redroid_width=720",
            "-e",
            "androidboot.redroid_height=1280",
            "-e",
            "androidboot.redroid_dpi=320",
            "-e",
            "ro.hardware.egl=swiftshader",
            "-e",
            "androidboot.redroid_net_ndns=1",
            "-e",
            "androidboot.redroid_net_dns1=1.1.1.1",
        ]
        # Binder is a kernel IPC device, not a display device.  Mount only binder.
        if os.path.exists("/dev/binderfs/binder"):
            cmd.extend(["--device", "/dev/binderfs/binder:/dev/binder"])
        elif os.path.exists("/dev/binder"):
            cmd.extend(["--device", "/dev/binder:/dev/binder"])
        if os.path.exists("/dev/ashmem"):
            cmd.extend(["--device", "/dev/ashmem:/dev/ashmem"])
        cmd.append(app.image or self.image)
        # Defensive assertion on the generated command, not just on host state.
        forbidden = (
            "--gpus",
            "--gpu",
            "--privileged",
            "--device=/dev/dri",
            "/dev/dri",
            "/dev/fb",
            "/dev/nvidia",
            "nvidia.com/gpu",
            "DISPLAY=",
            "vgem",
            "virtio-gpu",
        )
        joined = " ".join(cmd)
        lowered = joined.lower()
        if any(item.lower() in lowered for item in forbidden):
            raise DisplayForbidden("generated container command requested a display device")
        return cmd

    def start(self, app: AppSpec) -> str:
        self._display_check()
        name = self.container_name(app.app_id)
        self._command([self.runtime, "rm", "-f", name])
        data = self.data_dir(app.app_id)
        try:
            data.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise DropAlertError(
                ErrorCode.REDROID_START_FAILED,
                f"could not create the per-app data directory {data}: {exc}",
            ) from exc
        code, out, err = self._command(self.build_run_command(app), timeout=120)
        if code != 0:
            raise DropAlertError(ErrorCode.REDROID_START_FAILED, err or out)
        return out.strip() or name

    def is_running(self, app_id: str) -> bool:
        name = self.container_name(app_id)
        code, out, _ = self._command(
            [
                self.runtime,
                "inspect",
                "--format",
                "{{.State.Running}}",
                name,
            ],
            timeout=20,
        )
        return code == 0 and out.strip().lower() == "true"

    def stop(self, app: AppSpec | str, remove: bool = False) -> None:
        app_id = app.app_id if isinstance(app, AppSpec) else app
        name = self.container_name(app_id)
        if remove:
            self._command([self.runtime, "rm", "-f", name], timeout=60)
        else:
            self._command([self.runtime, "stop", "-t", "10", name], timeout=30)

    def adb_serial(self, app: AppSpec) -> str:
        return f"{self.adb_host}:{self._port_for(app.app_id)}"

    def wait_booted(self, app: AppSpec, timeout: float = 120.0) -> bool:
        """Wait for Redroid's Android userspace, not merely the container process."""
        serial = self.adb_serial(app)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            code, out, _ = self._command(["adb", "connect", serial], timeout=10)
            if code == 0:
                code, out, _ = self._command(
                    ["adb", "-s", serial, "shell", "getprop", "sys.boot_completed"], timeout=10
                )
                if code == 0 and out.strip() == "1":
                    return True
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(2.0, remaining))
        return False

    def health(self, app: AppSpec) -> dict[str, object]:
        name = self.container_name(app.app_id)
        code, out, err = self._command(
            [self.runtime, "inspect", "--format", "{{json .State}}", name], timeout=20
        )
        state: dict[str, object] = {"running": False}
        if code == 0:
            try:
                parsed = json.loads(out)
                state = parsed if isinstance(parsed, dict) else {"running": False, "raw": out}
            except ValueError:
                state = {"running": False, "raw": out}
        state["booted"] = False
        if state.get("Running") or state.get("running"):
            serial = self.adb_serial(app)
            c2, out2, _ = self._command(
                ["adb", "-s", serial, "shell", "getprop", "sys.boot_completed"], timeout=8
            )
            state["booted"] = c2 == 0 and out2.strip() == "1"
        return state

    def stats(self, app_id: str) -> dict[str, str]:
        name = self.container_name(app_id)
        code, out, _ = self._command(
            [
                self.runtime,
                "stats",
                "--no-stream",
                "--format",
                "{{.CPUPerc}}|{{.MemUsage}}|{{.MemPerc}}",
                name,
            ],
            timeout=20,
        )
        if code != 0 or not out:
            return {}
        parts = out.split("|")
        return {
            "cpu": parts[0] if parts else "",
            "memory": parts[1] if len(parts) > 1 else "",
            "memory_percent": parts[2] if len(parts) > 2 else "",
        }

    def list_managed(self) -> list[str]:
        code, out, _ = self._command(
            [
                self.runtime,
                "ps",
                "--filter",
                "label=drop-alert.managed=true",
                "--format",
                "{{.Names}}",
            ],
            timeout=20,
        )
        return [line.strip() for line in out.splitlines() if line.strip()] if code == 0 else []

    def reset_nonpersistent(self, app: AppSpec) -> None:
        """Remove the container while preserving the per-app host data dir."""
        self.stop(app, remove=True)
