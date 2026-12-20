"""Application-facing control plane shared by Telegram and the CLI.

Every mutating action here writes an audit entry.  The control plane never
returns a stored secret; it only reports whether one exists.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import secrets
import time
from datetime import datetime, timezone

from .alerts import AlertService, mask_buyer
from .config import Settings
from .delivery import DeliveryEngine
from .errors import DropAlertError, message
from .login import LoginService
from .models import Role, User
from .monitor import ResourceMonitor
from .redroid.manager import RedroidManager
from .secrets import SecretBox
from .store import Store

LOG = logging.getLogger(__name__)
TOKEN_SETTING = "telegram_token"


class ControlPlane:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        secretbox: SecretBox,
        delivery: DeliveryEngine,
        containers: RedroidManager,
        alerts: AlertService,
        monitor: ResourceMonitor,
        login: LoginService,
        started_at: float | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.secretbox = secretbox
        self.delivery = delivery
        self.containers = containers
        self.alerts = alerts
        self.monitor = monitor
        self.login = login
        self.started_at = time.time() if started_at is None else started_at

    # -- identity -----------------------------------------------------
    def user(self, telegram_id: int) -> User | None:
        return self.store.get_user(telegram_id)

    def authorize(self, telegram_id: int, minimum: Role = Role.VIEWER) -> bool:
        user = self.user(telegram_id)
        if user is None:
            self.store.audit(str(telegram_id), "authorization", "denied", "not on allowlist")
            return False
        order = {Role.VIEWER: 0, Role.ADMIN: 1, Role.OWNER: 2}
        return order[user.role] >= order[minimum]

    def bootstrap_owner(self, telegram_id: int) -> None:
        if not self.store.owner_exists() and telegram_id:
            self.store.add_user(telegram_id, Role.OWNER, "owner")
            self.store.audit(str(telegram_id), "bootstrap_owner", "created", "")

    def add_user(self, actor: int, telegram_id: int, role: str) -> str:
        if not self.authorize(actor, Role.OWNER):
            return "Only the owner can add users."
        try:
            parsed = Role.parse(role)
        except ValueError:
            return "Role must be owner, admin, or viewer."
        if parsed == Role.OWNER and self.store.get_user(telegram_id) is None:
            # Multiple owners are allowed, but only by explicit owner action.
            pass
        self.store.add_user(telegram_id, parsed, "", actor)
        self.store.audit(str(actor), "add_user", parsed.value, str(telegram_id))
        return f"Added Telegram user {telegram_id} as {parsed.value}."

    def remove_user(self, actor: int, telegram_id: int) -> str:
        if not self.authorize(actor, Role.OWNER):
            return "Only the owner can remove users."
        if actor == telegram_id:
            return "You cannot remove your own owner account."
        if self.store.remove_user(telegram_id):
            self.store.audit(str(actor), "remove_user", "removed", str(telegram_id))
            return f"Removed Telegram user {telegram_id}."
        return "That user was not found."

    def list_users(self) -> str:
        rows = self.store.list_users()
        if not rows:
            return "No authorized users yet."
        return "\n".join(f"{row['telegram_id']} — {row['role']} — {row['name']}" for row in rows)

    def create_invite(self, actor: int, role: str, ttl_seconds: int = 300) -> str:
        if not self.authorize(actor, Role.OWNER):
            return "Only the owner can create invites."
        try:
            parsed = Role.parse(role)
        except ValueError:
            return "Role must be owner, admin, or viewer."
        code = secrets.token_urlsafe(9)
        self.store.create_invite(code, parsed, actor, time.time() + ttl_seconds)
        self.store.audit(str(actor), "create_invite", parsed.value, "")
        return f"One-use invite code: {code} (valid for {ttl_seconds // 60} minutes)."

    def redeem_invite(self, telegram_id: int, code: str) -> str:
        role = self.store.consume_invite(code.strip(), telegram_id)
        if role is None:
            self.store.audit(str(telegram_id), "redeem_invite", "failed", "")
            return "That invite code is invalid, used, or expired."
        self.store.add_user(telegram_id, role, "", None)
        self.store.audit(str(telegram_id), "redeem_invite", role.value, "")
        return f"Invite accepted. You are now {role.value}."

    # -- status -------------------------------------------------------
    def status(self) -> str:
        metrics = self.monitor.snapshot()
        uptime = int(time.time() - self.started_at)
        hours, remainder = divmod(uptime, 3600)
        minutes, seconds = divmod(remainder, 60)
        apps = self.store.app_states()
        app_lines = []
        for app in apps:
            app_lines.append(
                f"{app['name']}: {'paused' if app['paused'] else 'active'}, "
                f"{'healthy' if app['healthy'] else 'unhealthy'}, "
                f"container {app['container_state']}, "
                f"login {self.store.get_setting('session:' + app['app_id'], 'unknown')}"
            )
        last = self.store.orders(limit=1)
        last_text = "none"
        if last:
            row = last[0]
            last_text = f"{row['order_id']} — {row['status']}"
            if row["error_code"]:
                last_text += f" [{row['error_code']}] {message(row['error_code'])}"
        return "\n".join(
            [
                "📊 Drop-Alert status",
                f"Host: {platform.node()} ({platform.platform()})",
                f"Uptime: {hours}h {minutes}m {seconds}s",
                f"CPU: {metrics['cpu_percent']}%  RAM: {metrics['ram_percent']}% "
                f"({metrics['ram_used_mb']}/{metrics['ram_total_mb']} MB)",
                f"Disk: {metrics['disk_percent']}% "
                f"({metrics['disk_used_gb']}/{metrics['disk_total_gb']} GB)",
                "Containers: " + ("; ".join(app_lines) if app_lines else "none"),
                f"Last transaction: {last_text}",
            ]
        )

    def apps_text(self) -> str:
        rows = self.store.app_states()
        if not rows:
            return "No applications configured."
        return "\n".join(
            f"{row['name']} ({row['app_id']}): paused={bool(row['paused'])}, "
            f"healthy={bool(row['healthy'])}, container={row['container_state']}, "
            f"session={self.store.get_setting('session:' + row['app_id'], 'unknown')}"
            for row in rows
        )

    def transactions(
        self,
        status: str | None = None,
        app_id: str | None = None,
        error_code: int | None = None,
        order_id: str | None = None,
        limit: int = 10,
    ) -> str:
        rows = self.store.orders(
            status=status, app_id=app_id, error_code=error_code, order_id=order_id, limit=limit
        )
        if not rows:
            return "No matching transactions."
        lines = []
        for row in rows:
            stamp = datetime.fromtimestamp(row["updated_at"], timezone.utc).strftime("%Y-%m-%d %H:%M")
            reason = message(row["error_code"]) if row["error_code"] else ""
            lines.append(
                f"{stamp} {row['application_id']} {row['order_id']} "
                f"{row['token_amount']} → {mask_buyer(row['buyer_user_id'])}: {row['status']}"
                + (f" [{row['error_code']}] {reason}" if reason else "")
            )
        return "\n".join(lines)

    def challenges_text(self) -> str:
        rows = self.store.pending_challenges()
        if not rows:
            return "No pending security challenges."
        return "\n".join(
            f"#{row['id']} {row['app_id']} order {row['order_id']} "
            f"({row['kind']}) expires {datetime.fromtimestamp(row['expires_at'], timezone.utc):%H:%M}"
            for row in rows
        )

    async def answer_challenge(self, actor: int, challenge_id: int, answer: str) -> str:
        if not self.authorize(actor, Role.ADMIN):
            return "Only an owner or admin can answer security challenges."
        try:
            result = await self.delivery.submit_challenge(challenge_id, answer, actor)
        except DropAlertError as exc:
            # Surface only the stable error number and plain-language reason;
            # the raw detail could contain the challenge answer or verification data.
            self.store.audit(str(actor), "answer_challenge", "failed", str(int(exc.code)))
            return f"Error {int(exc.code)}: {message(exc.code)}"
        except ValueError:
            self.store.audit(str(actor), "answer_challenge", "failed", "invalid")
            return "That challenge is no longer valid. A new one will appear if needed."
        except Exception:  # noqa: BLE001 - never echo challenge details
            LOG.warning("Challenge submission failed")
            self.store.audit(str(actor), "answer_challenge", "failed", "error")
            return "The security challenge could not be answered."
        self.store.audit(str(actor), "answer_challenge", "ok", str(challenge_id))
        return f"Challenge finished with status {result.status.value}."

    # -- applications and secrets ------------------------------------
    def pause(self, actor: int, app_id: str, paused: bool) -> str:
        if not self.authorize(actor, Role.ADMIN):
            return "Only an owner or admin can pause or resume applications."
        if app_id not in self.settings.apps and self.store.app_state(app_id) is None:
            return "Unknown application."
        self.store.set_app_paused(app_id, paused)
        if not paused:
            self.store.set_app_health(app_id, True, "")
        self.store.audit(str(actor), "pause" if paused else "resume", "ok", app_id)
        return f"{app_id} is now {'paused' if paused else 'active'}."

    def set_health(self, app_id: str, healthy: bool, reason: str) -> None:
        self.store.set_app_health(app_id, healthy, reason)
        if not healthy:
            self.store.set_app_paused(app_id, True)
            self.store.audit("system", "app_unhealthy", "paused", f"{app_id}: {reason}")

    def store_order_key(self, actor: int, app_id: str, key: str) -> str:
        if not self.authorize(actor, Role.OWNER):
            return "Only the owner can change order keys."
        if app_id not in self.settings.apps:
            return "Unknown application."
        if len(key) < 16:
            return "The order key must be at least 16 characters."
        self.store.save_order_key(app_id, self.secretbox.encrypt(key))
        self.store.audit(str(actor), "set_order_key", "updated", app_id)
        return f"Order key updated for {app_id}. The value will not be shown again."

    def store_credentials(self, actor: int, app_id: str, username: str, password: str) -> str:
        if not self.authorize(actor, Role.OWNER):
            return "Only the owner can change seller credentials."
        if app_id not in self.settings.apps:
            return "Unknown application."
        if not str(username).strip() or not str(password):
            return "A username and password are required."
        payload = json.dumps({"username": username, "password": password}, separators=(",", ":"))
        self.store.save_credential(app_id, self.secretbox.encrypt(payload))
        self.store.audit(str(actor), "set_credentials", "updated", app_id)
        return f"Credentials stored encrypted for {app_id}."

    def logout(self, actor: int, app_id: str) -> str:
        if not self.authorize(actor, Role.ADMIN):
            return "Only an owner or admin can log out an application."
        self.login.logout(app_id)
        self.store.audit(str(actor), "logout", "ok", app_id)
        return f"{app_id} logged out locally. Stored credentials were kept."

    def session_state(self, app_id: str) -> str:
        state = self.store.get_setting("session:" + app_id, "unknown")
        has_credentials = self.store.load_credential(app_id) is not None
        return f"{app_id}: session={state}, credentials={'stored' if has_credentials else 'missing'}"

    def set_alert_mode(self, actor: int, mode: str) -> str:
        if not self.authorize(actor, Role.OWNER):
            return "Only the owner can change alert settings."
        if mode not in {"all", "failures"}:
            return "Alert mode must be 'all' or 'failures'."
        self.store.set_setting("alert_mode", mode)
        self.store.audit(str(actor), "alert_mode", mode, "")
        return f"Alerts now show {mode}."

    def store_telegram_token(self, token: str) -> None:
        self.store.set_setting(TOKEN_SETTING, self.secretbox.encrypt(token).hex())
        self.store.audit("system", "telegram_token", "updated", "")

    def load_telegram_token(self) -> str:
        raw = self.store.get_setting(TOKEN_SETTING, "")
        if not raw:
            return os.environ.get(self.settings.telegram_token_env, "")
        try:
            return self.secretbox.decrypt(bytes.fromhex(raw))
        except Exception as exc:  # noqa: BLE001
            raise ValueError("stored Telegram token cannot be decrypted") from exc

    def usage(self) -> str:
        data = self.monitor.snapshot()
        warnings = self.monitor.warnings(data)
        return "\n".join(
            [
                "🖥 Resource usage",
                f"CPU: {data['cpu_percent']}%  load {data['load_1']}",
                f"RAM: {data['ram_used_mb']}/{data['ram_total_mb']} MB ({data['ram_percent']}%)",
                f"Disk: {data['disk_used_gb']}/{data['disk_total_gb']} GB ({data['disk_percent']}%)",
                "Warnings: " + ("; ".join(warnings) if warnings else "none"),
            ]
        )
