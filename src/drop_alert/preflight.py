"""VPS compatibility checker.

The checker is intentionally strict.  In particular it refuses any host that
exposes a VGA, 3D, or display controller, a DRM node, or an NVIDIA device.  That
requirement is non-negotiable even though many virtualized cloud plans expose an
emulated display adapter; such plans are simply not compatible with Drop-Alert.
"""

from __future__ import annotations

import re
import shlex
import subprocess
from dataclasses import dataclass, field
from typing import Callable

from .errors import ErrorCode, message

Runner = Callable[[str], tuple[int, str, str]]


def local_runner(command: str, timeout: int = 20) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            ["/bin/sh", "-c", command],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, "", str(exc)


@dataclass
class CheckResult:
    name: str
    ok: bool
    code: ErrorCode
    detail: str = ""
    reason: str = ""

    @property
    def sentence(self) -> str:
        if self.ok:
            return f"{self.name}: ok"
        if self.reason:
            return self.reason
        return message(self.code)


@dataclass
class PreflightReport:
    results: list[CheckResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(item.ok for item in self.results)

    @property
    def failures(self) -> list[CheckResult]:
        return [item for item in self.results if not item.ok]

    def first_failure(self) -> CheckResult | None:
        return self.failures[0] if self.failures else None

    def as_lines(self) -> list[str]:
        return [item.sentence for item in self.results]

    def require(self) -> PreflightReport:
        if not self.ok:
            failure = self.first_failure()
            assert failure is not None
            raise PreflightError(failure)
        return self


class PreflightError(RuntimeError):
    def __init__(self, failure: CheckResult) -> None:
        self.failure = failure
        super().__init__(failure.sentence)


# Any of these in a generated container command means a display/GPU device or a
# host graphics environment would be reachable, which is a hard refusal (D7).
DISPLAY_COMMAND_FLAGS = (
    "--gpus",
    "--gpu",
    "--privileged",
    "--device=/dev/dri",
    "/dev/dri",
    "/dev/fb",
    "/dev/nvidia",
    "nvidia.com/gpu",
    "DISPLAY=",
    "WAYLAND_DISPLAY=",
    "vgem",
    "virtio-gpu",
)


def command_has_display_flag(argv) -> str:
    """Return the offending token if ``argv`` requests a display/GPU device, else ``""``."""
    joined = " ".join(str(part) for part in argv).lower()
    for flag in DISPLAY_COMMAND_FLAGS:
        if flag.lower() in joined:
            return flag
    return ""


class PreflightChecker:
    """Run immutable checks against a local or SSH command runner."""

    def __init__(self, runner: Runner = local_runner) -> None:
        self.run = runner

    def _check(self, name: str, code: ErrorCode, command: str, predicate: Callable[[str], bool]) -> CheckResult:
        rc, out, err = self.run(command)
        try:
            ok = rc == 0 and bool(predicate(out))
        except (ValueError, TypeError):
            # Unparseable output means the requirement is not proven: refuse.
            ok = False
        return CheckResult(name, ok, code, err or out)

    def check_no_display_device(self) -> CheckResult:
        # Class IDs: 0x030000 VGA, 0x030100 XGA, 0x030200 3D, 0x038000 display.
        # Every known GPU/display node and framebuffer is inspected; any hit is
        # a hard refusal.  There is no headless fallback that tolerates a device.
        command = (
            "printf 'DRM\\n'; ls -1 /sys/class/drm 2>/dev/null | grep -v '^version$' || true; "
            "printf 'GRAPHICS\\n'; ls -1 /sys/class/graphics 2>/dev/null || true; "
            "printf 'FB\\n'; cat /proc/fb 2>/dev/null || true; "
            "printf 'PCI\\n'; for f in /sys/bus/pci/devices/*/class; do "
            "[ -r \"$f\" ] && cat \"$f\" && echo; done 2>/dev/null || true; "
            "printf 'NVIDIA\\n'; ls -1 /dev/nvidia* /proc/driver/nvidia 2>/dev/null || true; "
            "printf 'DRMDEV\\n'; ls -1 /dev/dri 2>/dev/null || true; "
            "printf 'GPU\\n'; ls -1 /dev/fb* /dev/vchiq /dev/vcio /dev/vcsm "
            "/dev/mali* /dev/kgsl-3d0 /dev/pvr 2>/dev/null || true; "
            "printf 'LSPCI\\n'; (lspci 2>/dev/null | grep -Ei "
            "'(^| )(vga|3d|display) controller' || true)"
        )
        rc, out, err = self.run(command)
        if rc != 0:
            return CheckResult(
                "headless display check", False, ErrorCode.VGA_GPU_DETECTED, err or "unable to inspect"
            )
        headers = {"DRM", "GRAPHICS", "FB", "PCI", "NVIDIA", "DRMDEV", "GPU", "LSPCI"}
        display_classes = re.findall(r"0x03[0-9a-f]{4}", out.lower())
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        sections: dict[str, list[str]] = {}
        current = ""
        for line in lines:
            if line in headers:
                current = line
                sections[current] = []
            elif current:
                sections[current].append(line)
        detected = bool(display_classes)
        for name in ("DRM", "GRAPHICS", "FB", "NVIDIA", "DRMDEV", "GPU", "LSPCI"):
            detected = detected or bool(sections.get(name))
        if not detected:
            data_text = "\n".join(line for line in lines if line not in headers)
            detected = bool(
                re.search(
                    r"(?i)(?:\b(?:nvidia|drm|vga|gpu|graphics|display controller)\b|/dev/dri|/dev/fb)",
                    data_text,
                )
            )
        return CheckResult(
            "no VGA/GPU/display device",
            not detected,
            ErrorCode.VGA_GPU_DETECTED,
            "a VGA, GPU, DRM, framebuffer, or display device is present",
        )

    def check_os(self) -> CheckResult:
        rc, out, _ = self.run(". /etc/os-release 2>/dev/null && printf '%s %s' \"$ID\" \"$VERSION_ID\"")
        ok = rc == 0 and bool(
            re.match(r"^(debian (11|12)|ubuntu (22\.04))", out.strip(), re.IGNORECASE)
        )
        return CheckResult(
            "Debian 11/12 or Ubuntu 22.04",
            ok,
            ErrorCode.PREFLIGHT_FAILED,
            out,
            "This server is not Debian 11/12 or Ubuntu 22.04.",
        )

    def check_arch(self) -> CheckResult:
        rc, out, _ = self.run("uname -m")
        ok = rc == 0 and out.strip() in {"x86_64", "aarch64"}
        return CheckResult(
            "x86_64 or aarch64",
            ok,
            ErrorCode.PREFLIGHT_FAILED,
            out,
            "This server is not x86_64 or aarch64.",
        )

    def check_kernel(self) -> CheckResult:
        rc, out, _ = self.run("uname -r")
        ok = False
        if rc == 0:
            match = re.match(r"(\d+)\.(\d+)", out)
            if match:
                ok = (int(match.group(1)), int(match.group(2))) >= (5, 4)
        return CheckResult(
            "kernel 5.4 or newer",
            ok,
            ErrorCode.PREFLIGHT_FAILED,
            out,
            "This server does not run a 5.4 or newer 2022-era kernel.",
        )

    def check_page_size(self) -> CheckResult:
        return self._check(
            "4 KB page size",
            ErrorCode.PAGE_SIZE_UNSUPPORTED,
            "getconf PAGESIZE 2>/dev/null || true",
            lambda out: out.strip() == "4096",
        )

    def check_ipv6(self) -> CheckResult:
        def has_non_loopback(out: str) -> bool:
            loopback = "0" * 31 + "1"
            addresses = [line.split()[0].lower() for line in out.splitlines() if line.strip()]
            return any(address != loopback for address in addresses)

        return self._check(
            "IPv6 support",
            ErrorCode.IPV6_UNAVAILABLE,
            "cat /proc/net/if_inet6 2>/dev/null || true",
            has_non_loopback,
        )

    def check_binder(self) -> CheckResult:
        command = (
            "test -e /dev/binderfs/binder -o -e /dev/binder && echo present || true; "
            "grep -qw binderfs /proc/filesystems 2>/dev/null && echo binderfs || true; "
            "lsmod 2>/dev/null | grep -q '^binder_linux' && echo module || true; "
            "modprobe -n binder_linux 2>/dev/null && echo loadable || true"
        )
        rc, out, err = self.run(command)
        ok = rc == 0 and any(token in out for token in ("present", "binderfs", "module", "loadable"))
        return CheckResult("Binder/Binderfs", ok, ErrorCode.BINDER_UNAVAILABLE, err or out)

    def check_ashmem(self) -> CheckResult:
        command = (
            "test -e /dev/ashmem && echo ashmem || true; "
            "test -e /dev/ashmemfs && echo ashmemfs || true; "
            "grep -q memfd_create /proc/kallsyms 2>/dev/null && echo memfd || true"
        )
        return self._check(
            "ashmem or memfd",
            ErrorCode.ASHMEM_MEMFD_UNAVAILABLE,
            command,
            lambda out: bool(out.strip()),
        )

    def check_dmabuf(self) -> CheckResult:
        command = (
            "test -d /dev/dma_heap && echo dmabuf || true; "
            "ls /dev/dma_heap/* >/dev/null 2>&1 && echo heaps || true; "
            "test -e /dev/ion && echo ion || true; "
            "modprobe -n dma_heap 2>/dev/null && echo loadable || true"
        )
        return self._check(
            "DMA-BUF heaps or ION",
            ErrorCode.DMABUF_ION_UNAVAILABLE,
            command,
            lambda out: bool(out.strip()),
        )

    def check_module_permission(self) -> CheckResult:
        command = "id -u; sudo -n true 2>/dev/null && echo sudo || true"
        rc, out, err = self.run(command)
        lines = out.strip().splitlines()
        is_root = bool(lines and lines[0].strip() == "0")
        ok = rc == 0 and (is_root or "sudo" in out)
        return CheckResult("root or passwordless sudo", ok, ErrorCode.MODULE_LOAD_DENIED, err or out)

    def check_runtime(self) -> CheckResult:
        command = (
            "docker version --format '{{.Server.Version}}' 2>/dev/null || true; "
            "podman version --format '{{.Version}}' 2>/dev/null || true"
        )
        rc, out, err = self.run(command)
        ok = rc == 0 and bool(re.search(r"\d+\.\d+", out))
        return CheckResult("Docker or Podman", ok, ErrorCode.CONTAINER_RUNTIME_MISSING, err or out)

    def check_cpu(self) -> CheckResult:
        def enough(out: str) -> bool:
            lines = [line.strip() for line in out.splitlines() if line.strip()]
            return bool(lines) and int(lines[0]) >= 2

        return self._check(
            "at least 2 vCPU",
            ErrorCode.RESOURCE_LIMIT,
            "nproc 2>/dev/null || getconf _NPROCESSORS_ONLN",
            enough,
        )

    def check_memory(self) -> CheckResult:
        def enough(out: str) -> bool:
            match = re.search(r"MemTotal:\s+(\d+)\s+kB", out)
            if not match:
                return False
            return int(match.group(1)) >= 3_700_000

        return self._check(
            "at least 4 GB RAM",
            ErrorCode.RESOURCE_LIMIT,
            "grep MemTotal /proc/meminfo",
            enough,
        )

    def check_disk(self) -> CheckResult:
        def enough(out: str) -> bool:
            match = re.search(r"(\d+)\s+(\d+)\s+(\d+)\s+\d+%", out)
            if not match:
                return False
            total_kb = int(match.group(1))
            available_kb = int(match.group(3))
            return total_kb >= 24_000_000 and available_kb >= 5_000_000

        return self._check(
            "at least 25 GB disk with 5 GB free",
            ErrorCode.RESOURCE_LIMIT,
            "df -Pk /var/lib 2>/dev/null | tail -1",
            enough,
        )

    def check_container_command(self, argv) -> CheckResult:
        """Refuse a generated run command that asks for a GPU/display device."""
        flag = command_has_display_flag(argv)
        return CheckResult(
            "no GPU/display flag in container command",
            not flag,
            ErrorCode.VGA_GPU_DETECTED,
            "container command requested a display device: " + flag,
        )

    def check_app_disk(self, app_data_dir: str, min_free_bytes: int = 2_000_000_000) -> CheckResult:
        """Refuse to start an app container when its bind mount is nearly full (D5)."""

        def enough(out: str) -> bool:
            match = re.search(r"(\d+)\s+(\d+)\s+(\d+)\s+\d+%", out)
            if not match:
                return False
            return int(match.group(3)) * 1024 >= min_free_bytes

        command = f"df -Pk {shlex.quote(app_data_dir)} 2>/dev/null | tail -1"
        return self._check("app data disk has free space", ErrorCode.DISK_FULL, command, enough)

    def check_no_desktop(self) -> CheckResult:
        command = (
            "for p in Xorg Xvfb X Xwayland gnome-shell plasmashell kwin_wayland "
            "weston sway wayfire gdm gdm3 sddm lightdm lxdm; do "
            "pgrep -x \"$p\" >/dev/null 2>&1 && echo \"$p\" || true; done; true"
        )
        return self._check(
            "no X server or desktop",
            ErrorCode.VGA_GPU_DETECTED,
            command,
            lambda out: not out.strip(),
        )

    def run_all(self, load_modules: bool = False) -> PreflightReport:
        report = PreflightReport()
        # Display checks come first: no other work is allowed on such a host.
        report.results.append(self.check_no_display_device())
        report.results.append(self.check_no_desktop())
        report.results.append(self.check_os())
        report.results.append(self.check_arch())
        report.results.append(self.check_kernel())
        report.results.append(self.check_page_size())
        report.results.append(self.check_ipv6())
        report.results.append(self.check_binder())
        report.results.append(self.check_ashmem())
        report.results.append(self.check_dmabuf())
        report.results.append(self.check_module_permission())
        report.results.append(self.check_runtime())
        report.results.append(self.check_cpu())
        report.results.append(self.check_memory())
        report.results.append(self.check_disk())
        return report

    def assert_compatible(self) -> PreflightReport:
        return self.run_all().require()
