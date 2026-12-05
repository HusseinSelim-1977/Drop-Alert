"""Seller-session management.

Credentials are decrypted only in memory, used for the deterministic login
script, and then dropped.  The Android session itself is kept in the Redroid data
volume so it survives container restarts.  Passwords never enter logs.
"""

from __future__ import annotations

import asyncio
import json
import logging

from .automation.base import AutomationRegistry, ChallengeRequired
from .config import Settings
from .redroid.manager import RedroidManager
from .secrets import SecretBox
from .store import Store

LOG = logging.getLogger(__name__)


class LoginService:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        secretbox: SecretBox,
        containers: RedroidManager,
        registry: AutomationRegistry,
    ) -> None:
        self.settings = settings
        self.store = store
        self.secretbox = secretbox
        self.containers = containers
        self.registry = registry

    def credentials(self, app_id: str) -> dict[str, str] | None:
        ciphertext = self.store.load_credential(app_id)
        if ciphertext is None:
            return None
        try:
            data = json.loads(self.secretbox.decrypt(ciphertext))
            return {"username": str(data["username"]), "password": str(data["password"])}
        except Exception:  # noqa: BLE001
            LOG.error("stored credentials for %s cannot be decrypted", app_id)
            return None

    async def login(self, app_id: str) -> str:
        app = self.settings.apps.get(app_id)
        if app is None:
            return "Unknown application."
        credentials = self.credentials(app_id)
        if credentials is None:
            return "No stored credentials. Add them from the SSH tools first."
        try:
            await asyncio.to_thread(self.containers.start, app)
            booted = await asyncio.to_thread(self.containers.wait_booted, app, 60.0)
            if not booted:
                self.store.set_setting("session:" + app_id, "container_failed")
                return "The Redroid container did not boot."
            from .automation.base import ADB

            automation = self.registry.create(app, ADB(self.containers.adb_serial(app)))  # type: ignore[arg-type]
            ok = await asyncio.to_thread(
                automation.login, credentials["username"], credentials["password"]
            )
            status = "logged_in" if ok else "login_unconfirmed"
            self.store.set_setting("session:" + app_id, status)
            self.store.audit("system", "login", status, app_id)
            return "Login succeeded." if ok else "Login could not be confirmed."
        except ChallengeRequired:
            self.store.set_setting("session:" + app_id, "needs_human")
            return (
                "Login needs a security challenge. Use the Security menu or complete it "
                "through the delivery flow."
            )
        except Exception as exc:  # noqa: BLE001
            self.store.set_setting("session:" + app_id, "login_failed")
            LOG.warning("login failed for %s: %s", app_id, exc)
            return "Login failed. Check the application profile and credentials."
        finally:
            credentials = None

    def logout(self, app_id: str) -> None:
        app = self.settings.apps.get(app_id)
        if app is not None:
            self.containers.stop(app)
        self.store.set_setting("session:" + app_id, "logged_out")
        self.store.audit("system", "logout", "ok", app_id)

    def session(self, app_id: str) -> str:
        return self.store.get_setting("session:" + app_id, "unknown")
