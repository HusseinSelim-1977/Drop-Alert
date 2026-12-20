"""Phase A: app presence and install fallback chain.

This runs during ``PREPARATION`` (no 30-second cap).  It never sends tokens; the
delivery transaction timer starts later, from a warm, logged-in session.

Fallback order, stopping at the first that works:

1. Already installed -> verify the pinned version and signing digest, continue.
2. Cached APK in ``apk_dir`` -> its SHA-256 must equal ``apk_sha256`` exactly.
   A mismatch is a hard refusal; the APK is never installed.
3. Play Store -> only when the image has GApps *and* a provisioned Google
   account exists.  A Play Store login challenge is the human path.
4. Otherwise -> ``NEEDS_REVIEW`` (``APP_UNHEALTHY``) and an operator alert.
   The engine never guesses.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from ..errors import DropAlertError, ErrorCode
from .base import ADB, AutomationProfile


class InstallError(DropAlertError):
    """Preparation failure.  Nothing was sent, so the order stays retryable."""


@dataclass(frozen=True)
class InstallResult:
    installed: bool
    version_name: str
    source: str  # already-installed | apk-cache | play-store
    check_only: bool = False


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(str(path), "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_digest(value: str) -> str:
    """Lower-case and strip separators from a certificate/APK digest."""
    return re.sub(r"[^0-9a-f]", "", str(value).lower())


def _version_tuple(value: str) -> tuple[int, ...]:
    parts = [int(part) for part in re.findall(r"\d+", str(value))]
    if not parts:
        raise ValueError("no numeric version parts")
    return tuple(parts)


def _version_gte(version: str, minimum: str) -> bool:
    try:
        current = _version_tuple(version)
        required = _version_tuple(minimum)
    except ValueError:
        return str(version) == str(minimum)
    width = max(len(current), len(required))
    current += (0,) * (width - len(current))
    required += (0,) * (width - len(required))
    return current >= required


class AppInstaller:
    """Resolve a missing application to an installed one, deterministically."""

    def __init__(
        self,
        adb: ADB,
        profile: AutomationProfile,
        apk_dir: str = "",
        play_store_available: bool = False,
        google_account_present: bool = False,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        install_timeout: float = 600.0,
        poll_interval: float = 2.0,
    ) -> None:
        self.adb = adb
        self.profile = profile
        self.apk_dir = apk_dir or profile.apk_dir
        self.play_store_available = play_store_available
        self.google_account_present = google_account_present
        self.clock = clock
        self.sleeper = sleeper
        self.install_timeout = install_timeout
        self.poll_interval = poll_interval

    # -- presence / version ---------------------------------------------------
    def installed_version(self) -> Optional[str]:
        out = self.adb.shell("pm", "list", "packages", self.profile.package)
        marker = f"package:{self.profile.package}"
        if not any(line.strip() == marker for line in out.splitlines()):
            return None
        dump = self.adb.shell("dumpsys", "package", self.profile.package)
        match = re.search(r"versionName=(\S+)", dump)
        return match.group(1) if match else "unknown"

    def _version_matches(self, version: str) -> bool:
        pinned = self.profile.version_name
        if pinned:
            return version == pinned
        minimum = self.profile.min_version
        if not minimum:
            return True
        if version == "unknown":
            return False
        return _version_gte(version, minimum)

    # -- signing --------------------------------------------------------------
    def verify_signing(self) -> None:
        expected = normalize_digest(self.profile.signing_sha256)
        if not expected:
            return
        dump = self.adb.shell("dumpsys", "package", self.profile.package)
        if expected not in normalize_digest(dump):
            raise InstallError(
                ErrorCode.APP_UNHEALTHY,
                "installed signing certificate does not match the pinned digest",
            )

    # -- APK cache ------------------------------------------------------------
    def _find_apk(self) -> Optional[Path]:
        if not self.apk_dir:
            return None
        base = Path(self.apk_dir)
        for suffix in (".apk", ".apks", ".xapk"):
            candidate = base / (self.profile.package + suffix)
            if candidate.is_file():
                return candidate
        return None

    def _verify_checksum(self, apk: Path) -> None:
        expected = normalize_digest(self.profile.apk_sha256)
        if not expected:
            raise InstallError(
                ErrorCode.APP_UNHEALTHY,
                "an APK is cached but the profile has no apk_sha256 to pin it",
            )
        if sha256_file(apk) != expected:
            raise InstallError(
                ErrorCode.APP_UNHEALTHY,
                "cached APK SHA-256 does not match the pinned value; refusing to install",
            )

    def _install_apk(self, apk: Path) -> None:
        if apk.suffix in (".apks", ".xapk"):
            self.adb.install_multiple(str(apk))
        else:
            self.adb.install(str(apk))

    # -- Play Store -----------------------------------------------------------
    def _install_from_play(self) -> None:
        url = "market://details?id=" + self.profile.package
        self.adb.shell("am", "start", "-a", "android.intent.action.VIEW", "-d", url)
        deadline = self.clock() + self.install_timeout
        tapped = False
        while self.clock() < deadline:
            if self.installed_version():
                return
            if not tapped and self.profile.store_install_button:
                dump = self.adb.dump()
                button = dump.first(self.profile.store_install_button)
                if button is not None:
                    self.adb.tap(*button.center)
                    tapped = True
            self.sleeper(self.poll_interval)
        raise InstallError(
            ErrorCode.APP_UNHEALTHY, "Play Store install did not complete before the deadline"
        )

    def _wait_installed(self, deadline: float, source: str) -> str:
        while self.clock() < deadline:
            version = self.installed_version()
            if version:
                return version
            self.sleeper(self.poll_interval)
        raise InstallError(
            ErrorCode.APP_UNHEALTHY, f"{source} install did not complete before the deadline"
        )

    # -- public ---------------------------------------------------------------
    def ensure_installed(self) -> InstallResult:
        version = self.installed_version()
        if version is not None:
            self.verify_signing()
            return InstallResult(True, version, "already-installed", not self._version_matches(version))

        apk = self._find_apk()
        if apk is not None:
            self._verify_checksum(apk)
            self._install_apk(apk)
            installed = self._wait_installed(self.clock() + self.install_timeout, "APK")
            self.verify_signing()
            return InstallResult(True, installed, "apk-cache", not self._version_matches(installed))

        if self.play_store_available and self.google_account_present:
            self._install_from_play()
            installed = self._wait_installed(self.clock() + self.install_timeout, "Play Store")
            self.verify_signing()
            return InstallResult(True, installed, "play-store", not self._version_matches(installed))

        raise InstallError(
            ErrorCode.APP_UNHEALTHY,
            "app is missing, no pinned APK is cached, and no provisioned Play Store account exists",
        )

    def prepare_device(self) -> None:
        """Grant only profile-listed permissions and disable animations."""
        for permission in self.profile.permissions:
            self.adb.shell("pm", "grant", self.profile.package, permission)
        for setting in (
            "window_animation_scale",
            "transition_animation_scale",
            "animator_duration_scale",
        ):
            self.adb.shell("settings", "put", "global", setting, "0")
