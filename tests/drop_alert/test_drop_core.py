from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import time

import pytest

from drop_alert.config import Settings
from drop_alert.events import Event, EventBus
from drop_alert.models import Order
from drop_alert.orders import HttpOrderSource, OrderFeedError
from drop_alert.secrets import SecretBox
from drop_alert.service import DropAlertService
from drop_alert.store import Store


def test_confirmed_order_and_hmac():
    order = Order("o1", "app", "buyer", 5, True)
    order.validate()
    signature = hmac.new(b"secret", order.canonical(), hashlib.sha256).hexdigest()
    assert order.verify_hmac("secret", signature)
    forged = Order("o1", "app", "buyer", 6, True)
    assert not forged.verify_hmac("secret", signature)


def test_unconfirmed_or_expired_orders_rejected():
    with pytest.raises(ValueError):
        Order.from_mapping({"order_id": "o", "buyer_user_id": "b", "token_amount": 1, "confirmed": False})
    with pytest.raises(ValueError):
        Order.from_mapping(
            {
                "order_id": "o",
                "buyer_user_id": "b",
                "token_amount": 1,
                "confirmed": True,
                "expires_at": time.time() - 1,
            }
        )


def test_http_source_rejects_bad_signature():
    class Response:
        headers = {"X-Signature": "bad"}

        def read(self, limit):
            return json.dumps({"orders": []}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def opener(request, timeout):
        return Response()

    source = HttpOrderSource(opener=opener)
    from drop_alert.models import AppSpec

    app = AppSpec("a", "A", "pkg", "profile", poll_url="https://example.test/orders")
    with pytest.raises(OrderFeedError):
        source.fetch(app, "0123456789abcdef")


def test_settings_reject_one_cpu_style_memory_and_validate_apps():
    settings = Settings.from_mapping(
        {
            "applications": [
                {
                    "app_id": "demo",
                    "name": "Demo",
                    "package": "com.example.demo",
                    "automation": "profile",
                    "memory_mb": 1536,
                }
            ]
        }
    )
    assert settings.apps["demo"].cpu_limit == 1.5


def test_settings_env_config_overrides_default(tmp_path, monkeypatch):
    config = tmp_path / "custom.json"
    config.write_text(
        json.dumps(
            {
                "applications": [
                    {
                        "app_id": "env-demo",
                        "name": "Env Demo",
                        "package": "com.example.envdemo",
                        "automation": "demo",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("DROP_ALERT_CONFIG", str(config))
    settings = Settings.load()
    assert settings.apps["env-demo"].name == "Env Demo"


def test_event_bus_handles_and_deduplicates():
    async def scenario():
        bus = EventBus()
        seen = []

        async def handler(event):
            seen.append(event.payload["id"])

        bus.subscribe("order", handler)
        await bus.start()
        assert await bus.publish(Event.create("order", id=1)) == 1
        assert await bus.publish(Event.create("order", id=1)) == 0
        await bus.flush()
        await bus.stop()
        return seen

    assert asyncio.run(scenario()) == [1]


def _service_settings(tmp_path):
    return Settings.from_mapping(
        {
            "data_dir": str(tmp_path / "data"),
            "log_dir": str(tmp_path / "logs"),
            "applications": [
                {
                    "app_id": "demo",
                    "name": "Demo",
                    "package": "com.example.demo",
                    "automation": "demo",
                }
            ],
        }
    )


def test_service_build_loads_encrypted_telegram_token(tmp_path, monkeypatch):
    master = os.urandom(32)
    monkeypatch.setenv("DROP_ALERT_MASTER_KEY", base64.b64encode(master).decode("ascii"))
    monkeypatch.setenv("DROP_ALERT_TELEGRAM_TOKEN", "env-token")
    settings = _service_settings(tmp_path)
    settings.ensure_directories()
    store = Store(settings.db_path)
    store.set_setting("telegram_token", SecretBox(master).encrypt("123:stored-token").hex())
    store.close()

    service = DropAlertService(settings)
    try:
        service.build()
        assert service.client is not None
        assert service.bot is not None
        assert service.client._token == "123:stored-token"
    finally:
        assert service.store is not None
        service.store.close()


def test_service_requeues_pending_orders_on_start(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "DROP_ALERT_MASTER_KEY", base64.b64encode(os.urandom(32)).decode("ascii")
    )
    settings = _service_settings(tmp_path)
    service = DropAlertService(settings)
    service.build()
    assert service.store is not None
    order = Order("pending-1", "demo", "buyer", 1, True)
    order.validate()
    assert service.store.enqueue_order(order) == "new"

    async def start_and_stop():
        service.stop_event = asyncio.Event()
        service.stop_event.set()
        await service.start()

    asyncio.run(start_and_stop())

    assert service._delivery_queues["demo"].qsize() == 1
