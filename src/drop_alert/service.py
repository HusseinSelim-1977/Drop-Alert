"""Event-driven Drop-Alert control service.

No web server and no inbound socket are created.  The only network operations are
outbound Telegram long polling and outbound order polling.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import Awaitable
from pathlib import Path
from typing import Callable

from .alerts import AlertService
from .automation.base import ADB, AutomationRegistry
from .config import Settings
from .control import ControlPlane
from .delivery import DeliveryEngine
from .events import EventBus
from .login import LoginService
from .models import AppSpec, DeliveryStatus
from .monitor import ResourceMonitor
from .orders import HttpOrderSource, OrderFeedError
from .ports import Notifier
from .redroid.manager import RedroidManager
from .secrets import SecretBox
from .store import Store

LOG = logging.getLogger(__name__)


class NullNotifier:
    async def send(self, text: str) -> bool:
        return False


class DropAlertService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.store: Store | None = None
        self.control: ControlPlane | None = None
        self.engine: DeliveryEngine | None = None
        self.bus: EventBus | None = None
        self.bot: object | None = None
        self.client: object | None = None
        # Created inside the running loop by ``start`` so Python 3.9 does not
        # bind the event to a default loop that ``asyncio.run`` later replaces.
        self.stop_event: asyncio.Event | None = None
        self.source = HttpOrderSource()
        self._delivery_queues: dict[str, asyncio.Queue] = {}
        self._workers: set[asyncio.Task] = set()
        self._tasks: set[asyncio.Task] = set()
        self._last_poll_error = 0.0
        self._last_health_alert = 0.0
        self._last_missing_key: dict[str, float] = {}

    # -- construction -------------------------------------------------
    def build(self) -> None:
        self.settings.ensure_directories()
        self.store = Store(self.settings.db_path)
        for app in self.settings.applications:
            self.store.upsert_app(app)
        owner = int(self.settings.owner_telegram_id or 0)
        self.secretbox = SecretBox()
        self.containers = RedroidManager(
            runtime=self.settings.redroid_runtime,
            image=self.settings.redroid_image,
            adb_host=self.settings.adb_host,
            adb_base_port=self.settings.adb_base_port,
            state_dir=self.settings.data_dir,
        )
        package_dir = Path(__file__).resolve().parent
        self.registry = AutomationRegistry(
            [str(package_dir / "automation" / "profiles"), str(Path(self.settings.data_dir) / "profiles")]
        )
        self.control = ControlPlane(
            self.settings,
            self.store,
            self.secretbox,
            None,  # type: ignore[arg-type]
            self.containers,
            None,  # type: ignore[arg-type]
            ResourceMonitor(self.store, self.containers, self.settings.data_dir),
            LoginService(self.settings, self.store, self.secretbox, self.containers, self.registry),
        )
        self.control.bootstrap_owner(owner)
        self.controller_ready = True
        token = ""
        try:
            token = self.control.load_telegram_token()
        except Exception:  # noqa: BLE001
            LOG.exception("Telegram token could not be loaded")
        if token:
            from .telegram.bot import TelegramBot
            from .telegram.client import TelegramClient

            self.client = TelegramClient(
                token,
                owner_chat_id=owner,
                timeout=self.settings.telegram_poll_timeout,
            )
            self.bot = TelegramBot(self.client, self.control, maintenance=self.maintenance)
        notifier: Notifier = self.client if self.client is not None else NullNotifier()  # type: ignore[assignment]
        self.alerts = AlertService(self.store, notifier, self.settings.alert_mode)
        self.control.alerts = self.alerts

        def automation_factory(app: AppSpec) -> object:
            adb = ADB(self.containers.adb_serial(app))
            return self.registry.create(app, adb)

        self.engine = DeliveryEngine(
            self.store,
            self.containers,
            self.alerts,
            automation_factory,  # type: ignore[arg-type]
            self.settings.apps,
            timeout_seconds=self.settings.deliver_timeout_seconds,
            challenge_timeout_seconds=self.settings.challenge_timeout_seconds,
        )
        self.bus = EventBus()
        self.engine.events = self.bus
        self.control.delivery = self.engine
        self._delivery_queues = {
            app.app_id: asyncio.Queue(maxsize=100)
            for app in self.settings.applications
            if app.enabled
        }

    # -- lifecycle ----------------------------------------------------
    async def start(self) -> None:
        if self.store is None or self.engine is None:
            self.build()
        assert self.store is not None
        if self.stop_event is None:
            self.stop_event = asyncio.Event()
        stop_event = self.stop_event
        assert stop_event is not None
        interrupted = self.store.recover_interrupted()
        if interrupted:
            await self.alerts.system(
                f"⚠️ {len(interrupted)} interrupted order(s) were marked NEEDS_REVIEW. Automatic retry is blocked.",
                "recovery",
            )
        self.store.audit("system", "service_start", "ok", "")
        if self.bus is not None:
            await self.bus.start()
        for app_id in self._delivery_queues:
            task = asyncio.create_task(self._delivery_worker(app_id), name=f"delivery-{app_id}")
            self._workers.add(task)
        await self._requeue_pending()
        self._spawn(self._poll_orders, "order-poll")
        self._spawn(self._flush_alerts, "alert-flush")
        self._spawn(self._housekeeping, "housekeeping")
        self._spawn(self._health_loop, "health")
        if self.bot is not None:
            self._spawn(self.bot.run, "telegram", stop_event)  # type: ignore[attr-defined]
        else:
            LOG.error("Telegram is not configured; alerts will be queued on disk")
        LOG.info("Drop-Alert service started")
        await stop_event.wait()
        await self.stop()

    async def _requeue_pending(self) -> None:
        """Requeue orders that were persisted but never claimed before a restart.

        PROCESSING orders are handled by ``recover_interrupted`` and become
        NEEDS_REVIEW; they are never retried here.
        """
        if self.store is None:
            return
        for row in self.store.orders(status=DeliveryStatus.PENDING.value, limit=200):
            queue = self._delivery_queues.get(row["application_id"])
            if queue is None:
                continue
            try:
                await asyncio.wait_for(queue.put(row["order_id"]), timeout=5.0)
            except (asyncio.QueueFull, asyncio.TimeoutError):
                LOG.error("delivery queue full while recovering %s", row["order_id"])

    def _spawn(self, func: Callable[..., Awaitable], name: str, *args: object) -> None:
        task: object = asyncio.create_task(func(*args), name=name)  # type: ignore[arg-type]
        self._tasks.add(task)  # type: ignore[arg-type]

    @property
    def _stopping(self) -> bool:
        return self.stop_event is not None and self.stop_event.is_set()

    async def stop(self) -> None:
        if self.stop_event is not None:
            self.stop_event.set()
        tasks = list(self._workers | self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=5.0,
                )
        if self.bus is not None:
            await self.bus.stop()
        if self.store is not None:
            self.store.audit("system", "service_stop", "ok", "")
        if self.store is not None:
            self.store.close()

    async def _delivery_worker(self, app_id: str) -> None:
        queue = self._delivery_queues[app_id]
        while not self._stopping:
            order_id = await queue.get()
            try:
                assert self.engine is not None
                await self.engine.deliver(order_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                LOG.exception("delivery worker failed for %s", app_id)
            finally:
                queue.task_done()

    # -- order polling ------------------------------------------------
    async def _poll_orders(self) -> None:
        assert self.store is not None and self.control is not None
        next_poll: dict[str, float] = {
            app.app_id: 0.0 for app in self.settings.applications if app.enabled
        }
        while not self._stopping:
            now = time.monotonic()
            wait = 5.0
            for app in self.settings.applications:
                if not app.enabled or app.app_id not in next_poll:
                    continue
                state = self.store.app_state(app.app_id) or {}
                if state.get("paused"):
                    next_poll[app.app_id] = now + 10
                    continue
                if now < next_poll[app.app_id]:
                    wait = min(wait, max(0.5, next_poll[app.app_id] - now))
                    continue
                key_cipher = self.store.load_order_key(app.app_id)
                if not key_cipher:
                    if now - self._last_missing_key.get(app.app_id, 0) > 3600:
                        self._last_missing_key[app.app_id] = now
                        await self.alerts.system(
                            f"⚠️ No ORDER_API_KEY is set for {app.name}; orders cannot be polled.",
                            "missing_order_key",
                        )
                    next_poll[app.app_id] = now + app.idle_poll_seconds
                    continue
                key = ""
                try:
                    key = self.secretbox.decrypt(key_cipher)
                    orders = await asyncio.to_thread(self.source.fetch, app, key)
                except OrderFeedError as exc:
                    self.store.audit("system", "order_poll", exc.code.name, app.app_id)
                    if now - self._last_poll_error > 300:
                        self._last_poll_error = now
                        await self.alerts.system(
                            f"⚠️ Order poll failed for {app.name}: {exc.detail or exc.code.name}",
                            "order_poll",
                        )
                    next_poll[app.app_id] = now + app.idle_poll_seconds
                    continue
                except Exception:  # noqa: BLE001
                    LOG.exception("order poll crashed for %s", app.app_id)
                    next_poll[app.app_id] = now + app.idle_poll_seconds
                    continue
                finally:
                    key = ""
                self.store.touch_poll(app.app_id)
                new_count = 0
                for order in orders:
                    result = self.store.enqueue_order(order)
                    if result == "new":
                        new_count += 1
                        try:
                            await asyncio.wait_for(
                                self._delivery_queues[app.app_id].put(order.order_id), timeout=5.0
                            )
                        except (asyncio.QueueFull, asyncio.TimeoutError):
                            LOG.error("delivery queue is full for %s", app.app_id)
                    elif result == "terminal":
                        self.store.audit("system", "order_duplicate", "ignored", order.order_id)
                pending = self.store.orders(status=DeliveryStatus.PENDING.value, app_id=app.app_id, limit=1)
                active = bool(pending) or new_count > 0
                next_poll[app.app_id] = now + (
                    app.active_poll_seconds if active else app.idle_poll_seconds
                )
                wait = min(wait, app.active_poll_seconds if active else 2.0)
            await asyncio.sleep(max(0.25, min(wait, 30.0)))

    # -- background loops --------------------------------------------
    async def _flush_alerts(self) -> None:
        while not self._stopping:
            try:
                await self.alerts.flush()
            except Exception:  # noqa: BLE001
                LOG.exception("alert flush failed")
            await asyncio.sleep(self.settings.alert_flush_seconds)

    async def _housekeeping(self) -> None:
        assert self.engine is not None
        while not self._stopping:
            try:
                await self.engine.expire_challenges()
                await self._requeue_pending()
                idle = {app.app_id: app.idle_seconds for app in self.settings.applications}
                await self.engine.reap_idle(idle)
            except Exception:  # noqa: BLE001
                LOG.exception("housekeeping failed")
            await asyncio.sleep(15)

    async def _health_loop(self) -> None:
        while not self._stopping:
            try:
                snap = await asyncio.to_thread(self.control.monitor.snapshot)  # type: ignore[union-attr]
                warnings = self.control.monitor.warnings(snap)  # type: ignore[union-attr]
                if warnings and time.time() - self._last_health_alert > 600:
                    self._last_health_alert = time.time()
                    await self.alerts.system("⚠️ Resource warning: " + "; ".join(warnings), "resource")
            except Exception:  # noqa: BLE001
                LOG.exception("health check failed")
            await asyncio.sleep(self.settings.health_interval_seconds)

    # -- Telegram maintenance ----------------------------------------
    async def maintenance(self, action: str) -> str:
        if action == "usage":
            return self.control.usage() if self.control else "Unavailable."
        if action == "logs":
            path = Path(self.settings.log_dir) / "drop_alert.log"
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]
                return "\n".join(lines) or "The log is empty."
            except OSError:
                return "The log file is not readable."
        if action == "restart":
            LOG.info("Restart requested — triggering graceful shutdown...")
            if self.stop_event is not None:
                self.stop_event.set()
            # Give start() time to unblock, run stop() (cancels tasks,
            # stops bus, writes audit, closes SQLite), then exit.
            asyncio.get_running_loop().call_later(2.0, os._exit, 0)
            return "Restart requested. systemd will bring the service back."
        if action == "rollback":
            script = Path("/usr/local/sbin/drop-alert-rollback")
            if not script.is_file():
                return "Rollback is not installed. Use the SSH deploy tool."
            return "Rollback must be run by the deploy tool; use `drop-alert rollback HOST`."
        return "Unknown server action."
