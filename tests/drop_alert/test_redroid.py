from __future__ import annotations

from dataclasses import replace

import pytest

from drop_alert.errors import DropAlertError, ErrorCode
from drop_alert.models import AppSpec
from drop_alert.redroid.manager import DisplayForbidden, RedroidManager, assert_headless

APP = AppSpec(
    app_id="demo",
    name="Demo",
    package="com.example.demo",
    automation="demo",
    cpu_limit=1.5,
    memory_mb=1536,
)


def test_container_command_is_headless_and_limited(monkeypatch):
    monkeypatch.setattr("os.path.exists", lambda path: False)
    manager = RedroidManager(display_check=lambda: None)
    cmd = manager.build_run_command(APP)
    joined = " ".join(cmd)
    assert "--cpus" in cmd and "1.50" in cmd
    assert "--memory" in cmd and "1536m" in cmd
    assert "androidboot.redroid_gpu_mode=swiftshader" in cmd
    assert "ro.hardware.egl=swiftshader" in cmd
    assert "127.0.0.1:5555:5555" in cmd
    assert "--gpus" not in joined
    assert "--privileged" not in joined
    assert "/dev/dri" not in joined
    assert "/dev/fb" not in joined
    assert "/dev/nvidia" not in joined
    assert "nvidia" not in joined.lower()
    assert "DISPLAY=" not in joined
    assert cmd[-1] == "redroid/redroid:11.0.0-latest"


def test_resources_cannot_exceed_one_point_five(monkeypatch):
    monkeypatch.setattr("os.path.exists", lambda path: False)
    manager = RedroidManager(display_check=lambda: None)
    big = replace(APP, cpu_limit=4.0, memory_mb=4096)
    cmd = manager.build_run_command(big)
    joined = " ".join(cmd)
    assert "1.50" in joined
    assert "1536m" in joined
    assert "4.00" not in joined
    assert "4096m" not in joined


def test_binder_is_allowed_but_display_is_not(monkeypatch):
    monkeypatch.setattr("os.path.exists", lambda path: path == "/dev/binderfs/binder")
    manager = RedroidManager(display_check=lambda: None)
    cmd = manager.build_run_command(APP)
    assert "/dev/binderfs/binder:/dev/binder" in " ".join(cmd)
    assert "/dev/dri" not in " ".join(cmd)


def test_runtime_display_gate_blocks_start(monkeypatch):
    monkeypatch.setattr("os.path.exists", lambda path: False)
    calls = []

    def runner(argv, timeout):
        calls.append(list(argv))
        return 0, "", ""

    def gate():
        raise DisplayForbidden("VGA")

    manager = RedroidManager(runner=runner, display_check=gate)
    with pytest.raises(DisplayForbidden):
        manager.start(APP)
    # The gate must run before any runtime command is issued.
    assert calls == []


def test_startup_failure_is_reported(monkeypatch):
    monkeypatch.setattr("os.path.exists", lambda path: False)

    def runner(argv, timeout):
        if "run" in argv:
            return 1, "", "startup failed"
        return 0, "", ""

    manager = RedroidManager(runner=runner, display_check=lambda: None)
    with pytest.raises(DropAlertError) as info:
        manager.start(APP)
    assert info.value.code == ErrorCode.REDROID_START_FAILED


def test_headless_check_rejects_vga(monkeypatch):
    from drop_alert.errors import ErrorCode
    from drop_alert.preflight import CheckResult

    class Checker:
        def check_no_display_device(self):
            return CheckResult("display", False, ErrorCode.VGA_GPU_DETECTED, "vga")

        def check_no_desktop(self):
            return CheckResult("desktop", True, ErrorCode.VGA_GPU_DETECTED, "")

    with pytest.raises(DisplayForbidden):
        assert_headless(Checker())


def test_headless_check_rejects_desktop():
    from drop_alert.errors import ErrorCode
    from drop_alert.preflight import CheckResult

    class Checker:
        def check_no_display_device(self):
            return CheckResult("display", True, ErrorCode.VGA_GPU_DETECTED, "")

        def check_no_desktop(self):
            return CheckResult("desktop", False, ErrorCode.VGA_GPU_DETECTED, "Xorg")

    with pytest.raises(DisplayForbidden):
        assert_headless(Checker())


def test_headless_check_passes_clean_host():
    from drop_alert.errors import ErrorCode
    from drop_alert.preflight import CheckResult

    class Checker:
        def check_no_display_device(self):
            return CheckResult("display", True, ErrorCode.VGA_GPU_DETECTED, "")

        def check_no_desktop(self):
            return CheckResult("desktop", True, ErrorCode.VGA_GPU_DETECTED, "")

    assert_headless(Checker())


def test_stop_and_reset_use_runtime():
    calls = []

    def runner(argv, timeout):
        calls.append(list(argv))
        return 0, "", ""

    manager = RedroidManager(runner=runner, display_check=lambda: None)
    manager.stop(APP)
    manager.reset_nonpersistent(APP)
    assert any("stop" in call for call in calls)
    assert any("rm" in call for call in calls)


def test_data_uses_per_app_host_bind_mount(monkeypatch):
    monkeypatch.setattr("os.path.exists", lambda path: False)
    manager = RedroidManager(state_dir="/var/lib/drop-alert", display_check=lambda: None)
    cmd = manager.build_run_command(APP)
    assert "/var/lib/drop-alert/demo:/data" in cmd
    assert not any("drop-alert-data-demo:" in part for part in cmd)


def test_data_dir_sanitises_the_app_id():
    manager = RedroidManager(state_dir="/srv/data", display_check=lambda: None)
    assert str(manager.data_dir("my app/../x")) == "/srv/data/my-app-..-x"


def test_start_creates_the_host_data_dir(monkeypatch, tmp_path):
    monkeypatch.setattr("os.path.exists", lambda path: False)
    calls = []

    def runner(argv, timeout):
        calls.append(list(argv))
        return 0, "cid", ""

    manager = RedroidManager(state_dir=str(tmp_path), runner=runner, display_check=lambda: None)
    manager.start(APP)
    assert (tmp_path / "demo").is_dir()
    run_call = next(call for call in calls if "run" in call)
    assert f"{tmp_path / 'demo'}:/data" in run_call
