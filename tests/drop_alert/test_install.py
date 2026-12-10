from __future__ import annotations

import hashlib

import pytest

from drop_alert.automation.base import ADB, AutomationProfile, UIDump
from drop_alert.automation.install import AppInstaller, InstallError, sha256_file
from drop_alert.errors import ErrorCode
from drop_alert.preflight import PreflightChecker


def xml(*nodes: str) -> str:
    return '<hierarchy rotation="0">' + "".join(nodes) + "</hierarchy>"


def node(text: str = "", rid: str = "", bounds: str = "[0,0][100,100]") -> str:
    return (
        f'<node text="{text}" resource-id="{rid}" content-desc="" class="android.widget.Button" '
        f'package="com.example.tokens" clickable="true" enabled="true" bounds="{bounds}" />'
    )


def make_profile(**overrides) -> AutomationProfile:
    data = {
        "profile_id": "demo",
        "version": "1",
        "package": "com.example.tokens",
        "transfer_entry": [{"resource_id_suffix": ":id/send"}],
        "user_field": [{"resource_id": "com.example.tokens:id/recipient"}],
        "amount_field": [{"resource_id": "com.example.tokens:id/amount"}],
        "review_button": [{"resource_id_suffix": ":id/review"}],
        "confirm_button": [{"resource_id_suffix": ":id/confirm"}],
        "success_texts": ["Transfer successful"],
        "failure_patterns": [],
        "challenge_keywords": ["otp"],
        "otp_field": [],
        "captcha_field": [],
        "challenge_submit": [],
    }
    data.update(overrides)
    return AutomationProfile.from_mapping(data)


class FakeInstallADB(ADB):
    def __init__(self, installed=None, version="1.0", signing="", dumps=(), auto_install=True):
        self.installed = installed
        self.version = version
        self.signing = signing
        self.dumps = list(dumps)
        self.auto_install = auto_install
        self.calls = []
        self.taps = []
        self.install_calls = []

    def shell(self, *parts, timeout=10):
        self.calls.append(parts)
        if parts[:2] == ("pm", "list"):
            return ("package:" + parts[-1] + "\n") if self.installed else ""
        if parts[:2] == ("dumpsys", "package"):
            if not self.installed:
                return ""
            return f"versionName={self.version}\nsignatures=[{self.signing}]\n"
        return ""

    def install(self, apk_path, timeout=180):
        self.install_calls.append(("install", str(apk_path)))
        if self.auto_install:
            self.installed = True

    def install_multiple(self, apk_path, timeout=180):
        self.install_calls.append(("install-multiple", str(apk_path)))
        if self.auto_install:
            self.installed = True

    def dump(self, timeout=12):
        return UIDump.parse(self.dumps.pop(0))

    def tap(self, x, y):
        self.taps.append((x, y))
        # Tapping the Play Store install button makes the package appear.
        self.installed = True


def test_already_installed_returns_version():
    adb = FakeInstallADB(installed=True, version="1.0")
    result = AppInstaller(adb, make_profile()).ensure_installed()
    assert result.installed is True
    assert result.source == "already-installed"
    assert result.version_name == "1.0"
    assert result.check_only is False
    assert adb.install_calls == []


def test_version_mismatch_is_check_only():
    adb = FakeInstallADB(installed=True, version="2.0")
    result = AppInstaller(adb, make_profile(version_name="1.0")).ensure_installed()
    assert result.source == "already-installed"
    assert result.check_only is True


def test_cached_apk_is_installed(tmp_path):
    apk = tmp_path / "com.example.tokens.apk"
    apk.write_bytes(b"fake-apk-bytes")
    profile = make_profile(apk_sha256=sha256_file(apk))
    adb = FakeInstallADB(installed=None, version="1.0")
    result = AppInstaller(adb, profile, apk_dir=str(tmp_path)).ensure_installed()
    assert result.source == "apk-cache"
    assert result.installed is True
    assert adb.install_calls and adb.install_calls[0][0] == "install"


def test_checksum_mismatch_is_refused(tmp_path):
    apk = tmp_path / "com.example.tokens.apk"
    apk.write_bytes(b"tampered")
    profile = make_profile(apk_sha256=hashlib.sha256(b"different").hexdigest())
    adb = FakeInstallADB(installed=None)
    with pytest.raises(InstallError) as info:
        AppInstaller(adb, profile, apk_dir=str(tmp_path)).ensure_installed()
    assert info.value.code == ErrorCode.APP_UNHEALTHY
    assert adb.install_calls == []


def test_play_store_path_installs():
    adb = FakeInstallADB(
        installed=None, dumps=[xml(node("Install", "com.example.tokens:id/install"))]
    )
    profile = make_profile(store_install_button=[{"resource_id_suffix": ":id/install"}])
    result = AppInstaller(
        adb,
        profile,
        play_store_available=True,
        google_account_present=True,
        poll_interval=0,
        sleeper=lambda _seconds: None,
    ).ensure_installed()
    assert result.source == "play-store"
    assert result.installed is True
    assert adb.taps


def test_play_unavailable_needs_review():
    adb = FakeInstallADB(installed=None)
    with pytest.raises(InstallError) as info:
        AppInstaller(adb, make_profile(), play_store_available=False).ensure_installed()
    assert info.value.code == ErrorCode.APP_UNHEALTHY


def test_install_timeout(tmp_path):
    apk = tmp_path / "com.example.tokens.apk"
    apk.write_bytes(b"never-installs")
    profile = make_profile(apk_sha256=sha256_file(apk))
    adb = FakeInstallADB(installed=None, auto_install=False)
    with pytest.raises(InstallError) as info:
        AppInstaller(adb, profile, apk_dir=str(tmp_path), install_timeout=0).ensure_installed()
    assert info.value.code == ErrorCode.APP_UNHEALTHY


def test_app_disk_low_is_refused():
    def runner(command):
        if command.startswith("df -Pk"):
            return 0, "Filesystem 1024 1 100000 90% /var/lib/drop-alert/demo/data\n", ""
        return 1, "", "unexpected"

    result = PreflightChecker(runner).check_app_disk("/var/lib/drop-alert/demo/data")
    assert not result.ok
    assert result.code == ErrorCode.DISK_FULL


def test_app_disk_plenty_passes():
    def runner(command):
        if command.startswith("df -Pk"):
            return 0, "Filesystem 1024 1 9000000 1% /var/lib/drop-alert/demo/data\n", ""
        return 1, "", "unexpected"

    result = PreflightChecker(runner).check_app_disk("/var/lib/drop-alert/demo/data")
    assert result.ok


def test_container_command_with_gpu_flag_refused():
    result = PreflightChecker(lambda command: (1, "", "")).check_container_command(
        ["docker", "run", "--gpus", "all", "redroid/redroid"]
    )
    assert not result.ok
    assert result.code == ErrorCode.VGA_GPU_DETECTED


def test_container_command_clean_passes():
    result = PreflightChecker(lambda command: (1, "", "")).check_container_command(
        ["docker", "run", "--cpus", "1.50", "--memory", "1536m", "redroid/redroid"]
    )
    assert result.ok
