"""Deterministic ADB + UI Automator automation.

No computer vision, no AI planning, and no private API calls are used.  Every
action is tied to a versioned selector profile.  If a required selector cannot be
identified the script stops, marks the application unhealthy, and never sends.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..errors import DropAlertError, ErrorCode
from ..models import AppSpec, ChallengeKind, ChallengeRequest, DeliveryResult, Order

_REDACTION_PATTERNS = (
    # Card-like numbers, including separators.
    (re.compile(r"\b(?:\d[ -]?){12,19}\b"), "[redacted]"),
    # OTP codes, balances and any other long digit run.
    (re.compile(r"\b\d{4,}\b"), "[redacted]"),
    # API keys, session tokens and similar long opaque strings.
    (re.compile(r"\b[A-Za-z0-9_\-]{24,}\b"), "[redacted]"),
)


def redact_text(value: str, limit: int = 200) -> str:
    """Remove secrets from screen text before it reaches logs or Telegram.

    Screens can show OTPs, balances, card numbers and keys.  Nothing parsed off
    the screen is ever written verbatim; long digit runs and opaque tokens are
    replaced before the text is truncated for storage.
    """
    text = str(value)
    for pattern, replacement in _REDACTION_PATTERNS:
        text = pattern.sub(replacement, text)
    return text[:limit]


class AutomationError(Exception):
    def __init__(self, code: ErrorCode, detail: str = "", screenshots_allowed: bool = False) -> None:
        self.code = code
        self.detail = detail
        super().__init__(detail or code.name)


class UIChanged(AutomationError):
    def __init__(self, detail: str = "") -> None:
        super().__init__(ErrorCode.APPLICATION_UI_CHANGED, detail)


class ChallengeRequired(AutomationError):
    def __init__(self, request: ChallengeRequest) -> None:
        self.request = request
        super().__init__(ErrorCode(request.code), request.prompt)


class ScreenTimeout(AutomationError):
    """A required screen did not appear before its deadline."""

    def __init__(self, detail: str = "") -> None:
        super().__init__(ErrorCode.APPLICATION_UI_CHANGED, detail)


class ADB:
    def __init__(
        self,
        serial: str,
        runner: Callable[[Sequence[str], int], tuple[int, str, str]] | None = None,
    ) -> None:
        self.serial = serial
        self._runner = runner or self._local

    @staticmethod
    def _local(argv: Sequence[str], timeout: int) -> tuple[int, str, str]:
        try:
            proc = subprocess.run(
                list(argv), capture_output=True, text=True, timeout=timeout, check=False
            )
            return proc.returncode, proc.stdout, proc.stderr
        except (OSError, subprocess.SubprocessError) as exc:
            return 127, "", str(exc)

    def shell(self, *parts: str, timeout: int = 10) -> str:
        argv = ["adb", "-s", self.serial, "shell", *parts]
        code, out, err = self._runner(argv, timeout)
        if code != 0:
            raise AutomationError(ErrorCode.REDROID_START_FAILED, err or out)
        return out

    def dump(self, timeout: int = 12) -> UIDump:
        remote = "/sdcard/drop_alert_window.xml"
        self.shell("uiautomator", "dump", remote, timeout=timeout)
        code, out, err = self._runner(
            ["adb", "-s", self.serial, "exec-out", "cat", remote], timeout
        )
        if code != 0 or not out.strip():
            raise AutomationError(ErrorCode.DELIVERY_UNKNOWN, err or "uiautomator dump failed")
        return UIDump.parse(out)

    def tap(self, x: int, y: int) -> None:
        self.shell("input", "tap", str(x), str(y))

    @staticmethod
    def _encode_input(value: str) -> str:
        # ADB input text cannot contain spaces; %s is its documented encoding.
        return value.replace(" ", "%s").replace("&", r"\&")

    def text(self, value: str) -> None:
        self.shell("input", "text", self._encode_input(value))

    def type_secret(self, value: str, timeout: int = 30) -> None:
        """Type a secret through a persistent ``adb shell`` stdin pipe.

        The secret is written to the child's stdin, so it never appears in the
        host ``argv`` (which is only ``adb -s <serial> shell``).
        """
        command = "input text " + self._encode_input(value) + "\n"
        try:
            proc = subprocess.Popen(
                ["adb", "-s", self.serial, "shell"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        except OSError as exc:
            raise AutomationError(ErrorCode.REDROID_START_FAILED, str(exc)) from exc
        try:
            proc.communicate(command, timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise AutomationError(
                ErrorCode.REDROID_START_FAILED, "secret typing timed out"
            ) from None

    def press_back(self) -> None:
        self.shell("input", "keyevent", "KEYCODE_BACK")

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None:
        self.shell("input", "swipe", str(x1), str(y1), str(x2), str(y2), str(duration_ms))

    def clear_focused(self) -> None:
        self.shell("input", "keyevent", "KEYCODE_MOVE_END")
        for _ in range(4):
            self.shell("input", "keyevent", "KEYCODE_DEL")

    def install(self, apk_path: str, timeout: int = 180) -> None:
        """Install a single APK.  Never used for cached secrets; path only."""
        argv = ["adb", "-s", self.serial, "install", "-r", str(apk_path)]
        code, out, err = self._runner(argv, timeout)
        if code != 0 or "Success" not in out:
            raise AutomationError(ErrorCode.REDROID_START_FAILED, err or out or "adb install failed")

    def install_multiple(self, apk_path: str, timeout: int = 180) -> None:
        """Install a split APK bundle (.apks/.xapk) with ``install-multiple``."""
        argv = ["adb", "-s", self.serial, "install-multiple", "-r", str(apk_path)]
        code, out, err = self._runner(argv, timeout)
        if code != 0 or "Success" not in out:
            raise AutomationError(
                ErrorCode.REDROID_START_FAILED, err or out or "adb install-multiple failed"
            )


@dataclass(frozen=True)
class Node:
    text: str = ""
    resource_id: str = ""
    description: str = ""
    class_name: str = ""
    package: str = ""
    clickable: bool = False
    enabled: bool = True
    focused: bool = False
    password: bool = False
    bounds: tuple[int, int, int, int] = (0, 0, 0, 0)

    @classmethod
    def from_element(cls, element: ET.Element) -> Node:
        attrs = element.attrib
        bounds = (0, 0, 0, 0)
        match = re.search(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", attrs.get("bounds", ""))
        if match:
            bounds = tuple(int(value) for value in match.groups())  # type: ignore[assignment]
        return cls(
            text=attrs.get("text", ""),
            resource_id=attrs.get("resource-id", ""),
            description=attrs.get("content-desc", ""),
            class_name=attrs.get("class", ""),
            package=attrs.get("package", ""),
            clickable=attrs.get("clickable", "false") == "true",
            enabled=attrs.get("enabled", "true") == "true",
            focused=attrs.get("focused", "false") == "true",
            password=attrs.get("password", "false") == "true",
            bounds=bounds,
        )

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return ((x1 + x2) // 2, (y1 + y2) // 2)

    @property
    def visible(self) -> bool:
        return self.bounds[2] > self.bounds[0] and self.bounds[3] > self.bounds[1]


@dataclass
class UIDump:
    nodes: list[Node] = field(default_factory=list)
    package: str = ""

    @classmethod
    def parse(cls, xml_text: str) -> UIDump:
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError as exc:
            raise AutomationError(ErrorCode.DELIVERY_UNKNOWN, "invalid UI dump") from exc
        nodes = [Node.from_element(element) for element in root.iter("node")]
        package = next((node.package for node in nodes if node.package), "")
        return cls(nodes=nodes, package=package)

    def text(self) -> str:
        return " ".join(
            filter(None, [*(node.text for node in self.nodes), *(node.description for node in self.nodes)])
        )

    def find(self, selector: Mapping[str, Any]) -> Node | None:
        for node in self.nodes:
            if not node.visible or not node.enabled:
                continue
            if "resource_id" in selector and selector["resource_id"] != node.resource_id:
                continue
            if "resource_id_suffix" in selector and not node.resource_id.endswith(
                str(selector["resource_id_suffix"])
            ):
                continue
            if "text" in selector and str(selector["text"]).casefold() != node.text.casefold():
                continue
            if "text_contains" in selector and str(selector["text_contains"]).casefold() not in (
                node.text.casefold()
            ):
                continue
            if "description" in selector and str(selector["description"]).casefold() != (
                node.description.casefold()
            ):
                continue
            if "description_contains" in selector and str(
                selector["description_contains"]
            ).casefold() not in node.description.casefold():
                continue
            if "class_contains" in selector and str(selector["class_contains"]) not in node.class_name:
                continue
            if "clickable" in selector and bool(selector["clickable"]) != node.clickable:
                continue
            if "focused" in selector and bool(selector["focused"]) != node.focused:
                continue
            if "password" in selector and bool(selector["password"]) != node.password:
                continue
            if "text_regex" in selector and not re.search(
                str(selector["text_regex"]), node.text, re.IGNORECASE
            ):
                continue
            return node
        return None

    def first(self, selectors: Sequence[Mapping[str, Any]]) -> Node | None:
        for selector in selectors:
            node = self.find(selector)
            if node is not None:
                return node
        return None

    def has_any_text(self, needles: Sequence[str]) -> bool:
        haystack = self.text().casefold()
        return any(needle.casefold() in haystack for needle in needles)


@dataclass(frozen=True)
class ScreenSpec:
    name: str
    required: list[dict[str, Any]] = field(default_factory=list)
    forbidden: list[dict[str, Any]] = field(default_factory=list)
    sensitive: bool = False
    challenge: str = ""


@dataclass
class AutomationProfile:
    profile_id: str
    version: str
    package: str
    transfer_entry: list[dict[str, Any]]
    user_field: list[dict[str, Any]]
    amount_field: list[dict[str, Any]]
    review_button: list[dict[str, Any]]
    confirm_button: list[dict[str, Any]]
    success_texts: list[str]
    failure_patterns: list[dict[str, Any]]
    challenge_keywords: list[str]
    otp_field: list[dict[str, Any]]
    captcha_field: list[dict[str, Any]]
    challenge_submit: list[dict[str, Any]]
    result_timeout_seconds: float = 15.0
    login: dict[str, Any] = field(default_factory=dict)
    # Phase A: install / version pinning.  All optional so existing profiles
    # keep loading unchanged; only apps that need install pinning set them.
    min_version: str = ""
    version_name: str = ""
    apk_sha256: str = ""
    signing_sha256: str = ""
    apk_dir: str = ""
    permissions: list[str] = field(default_factory=list)
    store_install_button: list[dict[str, Any]] = field(default_factory=list)
    tos_acknowledged: bool = False
    keep_warm: bool = False
    # Phase B: screen fingerprinting and known-dialog dismissal.
    screens: dict[str, ScreenSpec] = field(default_factory=dict)
    known_dialogs: list[dict[str, Any]] = field(default_factory=list)
    # Phase C: the untouched profile document, for flows used in Phases D/E.
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> AutomationProfile:
        new_style = "send_flow" in data
        if new_style:
            from .schema import validate_profile

            validate_profile(data)
        else:
            required = (
                "profile_id",
                "version",
                "package",
                "transfer_entry",
                "user_field",
                "amount_field",
                "review_button",
                "confirm_button",
                "success_texts",
                "failure_patterns",
                "challenge_keywords",
                "otp_field",
                "captcha_field",
                "challenge_submit",
            )
            missing = [key for key in required if key not in data]
            if missing:
                raise ValueError("automation profile missing: " + ", ".join(missing))
        screens: dict[str, ScreenSpec] = {}
        raw_screens = data.get("screens", {}) or {}
        if not isinstance(raw_screens, Mapping):
            raise ValueError("screens must be an object")
        for screen_name, spec in raw_screens.items():
            if not isinstance(spec, Mapping):
                raise ValueError(f"screen {screen_name} must be an object")
            screens[str(screen_name)] = ScreenSpec(
                name=str(screen_name),
                required=list(spec.get("required", [])),
                forbidden=list(spec.get("forbidden", [])),
                sensitive=bool(spec.get("sensitive", False)),
                challenge=str(spec.get("challenge", "")),
            )
        return cls(
            profile_id=str(data.get("profile_id", data.get("app_id", ""))),
            version=str(data.get("version", "1")),
            package=str(data.get("package", "")),
            transfer_entry=list(data.get("transfer_entry", [])),
            user_field=list(data.get("user_field", [])),
            amount_field=list(data.get("amount_field", [])),
            review_button=list(data.get("review_button", [])),
            confirm_button=list(data.get("confirm_button", [])),
            success_texts=[str(v) for v in data.get("success_texts", [])],
            failure_patterns=list(data.get("failure_patterns", [])),
            challenge_keywords=[str(v) for v in data.get("challenge_keywords", [])],
            otp_field=list(data.get("otp_field", [])),
            captcha_field=list(data.get("captcha_field", [])),
            challenge_submit=list(data.get("challenge_submit", [])),
            result_timeout_seconds=float(data.get("result_timeout_seconds", 15.0)),
            login=dict(data.get("login", {})),
            min_version=str(data.get("min_version", "")),
            version_name=str(data.get("version_name", "")),
            apk_sha256=str(data.get("apk_sha256", "")),
            signing_sha256=str(data.get("signing_sha256", "")),
            apk_dir=str(data.get("apk_dir", "")),
            permissions=[str(value) for value in data.get("permissions", [])],
            store_install_button=list(data.get("store_install_button", [])),
            tos_acknowledged=bool(data.get("tos_acknowledged", False)),
            keep_warm=bool(data.get("keep_warm", False)),
            screens=screens,
            known_dialogs=list(data.get("known_dialogs", [])),
            raw=dict(data),
        )


_APP_LOCKS: dict[str, threading.Lock] = {}
_APP_LOCKS_GUARD = threading.Lock()


def lock_for_app(app_id: str) -> threading.Lock:
    """One serialized automation per container/app (no concurrent UI drivers)."""
    with _APP_LOCKS_GUARD:
        lock = _APP_LOCKS.get(app_id)
        if lock is None:
            lock = threading.Lock()
            _APP_LOCKS[app_id] = lock
        return lock


class ProfileAutomation:
    """Versioned, selector-driven transfer flow for one application."""

    def __init__(
        self, profile: AutomationProfile, adb: ADB, app: AppSpec, clock=None, sleeper=None
    ) -> None:
        self.profile = profile
        self.adb = adb
        self.app = app
        self._phase = "new"
        self._order: Order | None = None
        self._challenge_kind = ChallengeKind.OTHER
        self._cancelled = False
        self._clock = clock or time.monotonic
        self._sleep = sleeper or time.sleep
        self._lock = lock_for_app(app.app_id)

    def cancel(self) -> None:
        self._cancelled = True

    # --- Phase B: deterministic UI engine (selector + polling only) ----------
    def dump_ui(self) -> UIDump:
        return self._dump()

    @staticmethod
    def _selectors(selector: Any) -> Sequence[Mapping[str, Any]]:
        if isinstance(selector, (list, tuple)):
            return selector
        return [selector]

    def _fingerprint(self, dump: UIDump) -> str:
        for screen in self.profile.screens.values():
            if not screen.required:
                continue
            has_required = all(dump.find(item) is not None for item in screen.required)
            has_forbidden = any(dump.find(item) is not None for item in screen.forbidden)
            if has_required and not has_forbidden:
                return screen.name
        return "UNKNOWN"

    def screen_fingerprint(self) -> str:
        return self._fingerprint(self._dump())

    def dismiss_known_dialogs(self, dump=None) -> bool:
        current = dump if dump is not None else self._dump()
        for selector in self.profile.known_dialogs:
            node = current.find(selector)
            if node is not None:
                self._tap(node)
                return True
        return False

    def wait_for_screen(self, name: str, timeout: float, interval: float = 0.3) -> UIDump:
        deadline = self._clock() + timeout
        while True:
            dump = self._dump()
            current = self._fingerprint(dump)
            if current == name:
                return dump
            if (
                current == "UNKNOWN"
                and self.profile.known_dialogs
                and self.dismiss_known_dialogs(dump)
            ):
                if self._clock() >= deadline:
                    raise ScreenTimeout(f"timed out waiting for screen {name}")
                self._sleep(interval)
                continue
            if self._clock() >= deadline:
                raise ScreenTimeout(f"timed out waiting for screen {name}")
            self._sleep(interval)

    def _resolve(self, selector: Any) -> Node:
        node = self._dump().first(self._selectors(selector))
        if node is None:
            raise UIChanged("selector target is not on screen")
        return node

    def tap(self, selector: Any) -> None:
        self._tap(self._resolve(selector))

    def type_text(self, selector: Any, value: str, secret: bool = False) -> None:
        node = self._resolve(selector)
        self._tap(node)
        self.adb.clear_focused()
        if secret:
            if not node.password:
                raise AutomationError(
                    ErrorCode.APPLICATION_UI_CHANGED,
                    "refusing to type a secret into a field that is not a password field",
                )
            self.adb.type_secret(value)
        else:
            self.adb.text(value)

    def clear_field(self, selector: Any) -> None:
        node = self._resolve(selector)
        self._tap(node)
        self.adb.clear_focused()

    def press_back(self) -> None:
        self.adb.press_back()

    def swipe_until(self, selector: Any, max_swipes: int = 5, duration_ms: int = 300) -> Node:
        selectors = self._selectors(selector)
        for _attempt in range(max_swipes + 1):
            node = self._dump().first(selectors)
            if node is not None:
                return node
            self.adb.swipe(360, 1000, 360, 400, duration_ms)
        raise UIChanged("element not found after swipes")

    def _dump(self) -> UIDump:
        return self.adb.dump()

    def _require(self, dump: UIDump, selectors: Sequence[Mapping[str, Any]], what: str) -> Node:
        node = dump.first(selectors)
        if node is None:
            raise UIChanged(f"required {what} is not on screen")
        return node

    def _tap(self, node: Node) -> None:
        self.adb.tap(*node.center)

    def _type_into(self, selectors: Sequence[Mapping[str, Any]], value: str, what: str) -> None:
        node = self._require(self._dump(), selectors, what)
        self._tap(node)
        self.adb.clear_focused()
        self.adb.text(value)

    def _open_app(self) -> None:
        self.adb.shell("monkey", "-p", self.profile.package, "-c", "android.intent.category.LAUNCHER", "1")

    def _on_challenge(self, dump: UIDump) -> bool:
        text = dump.text().casefold()
        has_otp = self.profile.otp_field and dump.first(self.profile.otp_field) is not None
        has_captcha = self.profile.captcha_field and dump.first(self.profile.captcha_field) is not None
        keyword = next(
            (word for word in self.profile.challenge_keywords if word.casefold() in text), ""
        )
        if not (has_otp or has_captcha or keyword):
            return False
        kind = ChallengeKind.CAPTCHA if has_captcha or "captcha" in keyword.casefold() else ChallengeKind.OTP
        code = ErrorCode.CAPTCHA_REQUIRED if kind == ChallengeKind.CAPTCHA else ErrorCode.OTP_REQUIRED
        self._challenge_kind = kind
        prompt = "Captcha required." if kind == ChallengeKind.CAPTCHA else "One-time password required."
        if keyword:
            prompt = f"{prompt} Screen says: {keyword}."
        raise ChallengeRequired(
            ChallengeRequest(
                code=int(code),
                kind=kind,
                prompt=prompt,
                order_id=self._order.order_id if self._order else "",
                application_id=self.app.app_id,
            )
        )

    def _wait_result(self, deadline: float) -> DeliveryResult:
        last_text = ""
        while time.monotonic() < deadline:
            if self._cancelled:
                return DeliveryResult.unknown(ErrorCode.DELIVERY_UNKNOWN, "delivery cancelled before result")
            dump = self._dump()
            last_text = dump.text()
            if dump.has_any_text(self.profile.success_texts):
                return DeliveryResult.delivered()
            for pattern in self.profile.failure_patterns:
                keywords = [str(v) for v in pattern.get("keywords", [])]
                if keywords and dump.has_any_text(keywords):
                    code = int(pattern.get("code", ErrorCode.DELIVERY_FAILED))
                    return DeliveryResult.failed(code, str(pattern.get("detail", ""))[:300])
            try:
                self._on_challenge(dump)
            except ChallengeRequired:
                raise
            time.sleep(0.6)
        if last_text:
            return DeliveryResult.unknown(ErrorCode.DELIVERY_UNKNOWN, redact_text(last_text))
        return DeliveryResult.unknown(ErrorCode.DELIVERY_UNKNOWN, "no result screen appeared")

    def run(self, order: Order) -> DeliveryResult:
        if self.profile.raw.get("send_flow"):
            from .transaction import DeliveryTransaction

            return DeliveryTransaction(self, order, getattr(self, "journal", None)).run()
        with self._lock:
            return self._run_locked(order)

    def _run_locked(self, order: Order) -> DeliveryResult:
        self._order = order
        self._open_app()
        time.sleep(1.0)
        dump = self._dump()
        if self.profile.package and dump.package and dump.package != self.profile.package:
            raise UIChanged("foreground package is not the expected application")
        if dump.first(self.profile.user_field) is None:
            entry = dump.first(self.profile.transfer_entry)
            if entry is None:
                raise UIChanged("transfer entry and buyer field are both missing")
            self._tap(entry)
            time.sleep(0.8)
            dump = self._dump()
        if dump.first(self.profile.user_field) is None:
            raise UIChanged("buyer UserID field is missing after opening transfer screen")
        self._type_into(self.profile.user_field, order.buyer_user_id, "buyer UserID field")
        self._type_into(self.profile.amount_field, str(order.token_amount), "token amount field")
        review = self._require(self._dump(), self.profile.review_button, "review button")
        self._tap(review)
        time.sleep(0.8)
        confirm = self._require(self._dump(), self.profile.confirm_button, "confirmation button")
        if self._cancelled:
            return DeliveryResult.unknown(ErrorCode.DELIVERY_UNKNOWN, "delivery cancelled before confirmation")
        self._tap(confirm)
        self._phase = "submitted"
        return self._wait_result(time.monotonic() + self.profile.result_timeout_seconds)

    def submit_challenge(self, answer: str) -> DeliveryResult:
        if self._phase != "submitted":
            raise AutomationError(ErrorCode.HUMAN_CHALLENGE_FAILED, "no transaction is awaiting a challenge")
        if not answer.strip() or len(answer) > 64:
            raise AutomationError(ErrorCode.HUMAN_CHALLENGE_FAILED, "invalid challenge answer")
        selectors = (
            self.profile.captcha_field
            if self._challenge_kind == ChallengeKind.CAPTCHA
            else self.profile.otp_field
        )
        try:
            self._type_into(selectors, answer, "challenge field")
            submit = self._require(self._dump(), self.profile.challenge_submit, "challenge submit button")
            self._tap(submit)
        finally:
            answer = ""  # never retain the value
        return self._wait_result(time.monotonic() + self.profile.result_timeout_seconds)

    def _raise_challenge_from_screens(self, dump: UIDump) -> None:
        """Raise ChallengeRequired when the current screen is a tagged challenge."""
        for screen in self.profile.screens.values():
            if not screen.challenge:
                continue
            required = self._selectors(screen.required)
            if not required or any(dump.find(sel) is None for sel in required):
                continue
            if screen.challenge == "captcha":
                kind = ChallengeKind.CAPTCHA
                code = ErrorCode.CAPTCHA_REQUIRED
            elif screen.challenge == "otp":
                kind = ChallengeKind.OTP
                code = ErrorCode.OTP_REQUIRED
            else:
                kind = ChallengeKind.OTHER
                code = ErrorCode.HUMAN_CHALLENGE_FAILED
            self._challenge_kind = kind
            self._phase = "login_challenge"
            raise ChallengeRequired(
                ChallengeRequest(
                    code=int(code),
                    kind=kind,
                    prompt="Challenge required for login: " + screen.challenge + ".",
                    order_id="",
                    application_id=self.app.app_id,
                )
            )

    def login(self, username: str, password: str) -> bool:
        """Deterministic login.  Reuses the persisted /data session when possible."""
        login = self.profile.login
        logged_in_check = self._selectors(self.profile.raw.get("logged_in_check", []))
        if not isinstance(login, dict) or (not login and not logged_in_check):
            return False
        self._open_app()
        self._sleep(1.0)
        dump = self._dump()
        # A stored /data session is reused without ever touching the credential form.
        if logged_in_check and dump.first(logged_in_check) is not None:
            self._phase = "logged_in"
            return True
        if not login:
            raise AutomationError(ErrorCode.EXPIRED_SESSION, "login is required but no flow is defined")
        self._type_into(login.get("username", []), username, "username field")
        # The password must reach a real password field and travel over stdin,
        # never as a host argv element or a plain input-text command.
        password_selectors = self._selectors(login.get("password", []))
        node = self._require(self._dump(), password_selectors, "password field")
        if not node.password:
            raise AutomationError(
                ErrorCode.APPLICATION_UI_CHANGED,
                "refusing to type a secret into a field that is not a password field",
            )
        self._tap(node)
        self.adb.clear_focused()
        self.adb.type_secret(password)
        button = self._require(self._dump(), login.get("submit", []), "login button")
        self._tap(button)
        self._sleep(1.0)
        dump = self._dump()
        if dump.has_any_text(login.get("success_texts", [])):
            self._phase = "logged_in"
            return True
        self._raise_challenge_from_screens(dump)
        if dump.has_any_text(login.get("invalid_texts", [])):
            raise AutomationError(ErrorCode.INVALID_CREDENTIALS, "login rejected")
        if dump.first(login.get("otp_field", [])) is not None:
            self._challenge_kind = ChallengeKind.OTP
            self._phase = "login_challenge"
            raise ChallengeRequired(
                ChallengeRequest(
                    code=int(ErrorCode.OTP_REQUIRED),
                    kind=ChallengeKind.OTP,
                    prompt="One-time password required for login.",
                    order_id="",
                    application_id=self.app.app_id,
                )
            )
        raise AutomationError(ErrorCode.EXPIRED_SESSION, "login state could not be confirmed")


def load_profile(path: str) -> AutomationProfile:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot load automation profile {path}") from exc
    return AutomationProfile.from_mapping(data)


class AutomationRegistry:
    def __init__(self, profile_dirs: Sequence[str] = ()) -> None:
        self._dirs = [Path(item) for item in profile_dirs]
        self._cache: dict[str, AutomationProfile] = {}

    def profile(self, name: str) -> AutomationProfile:
        if name in self._cache:
            return self._cache[name]
        candidates = [Path(name)]
        candidates.extend(Path(directory) / f"{name}.json" for directory in self._dirs)
        for candidate in candidates:
            if candidate.is_file():
                profile = load_profile(str(candidate))
                self._cache[name] = profile
                return profile
        raise DropAlertError(ErrorCode.CONFIGURATION_ERROR, f"automation profile not found: {name}")

    def create(self, app: AppSpec, adb: ADB) -> ProfileAutomation:
        return ProfileAutomation(self.profile(app.automation), adb, app)
