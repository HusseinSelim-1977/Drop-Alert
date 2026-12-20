from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from fiction.communication.notifications import NotificationService
from fiction.communication.ssh_gateway import SSHGateway
from fiction.communication.transport import RetryPolicy, Transport, send_with_retry
from fiction.core.exceptions import SecurityError
from fiction.models.events import Event
from fiction.security.audit import AuditLog
from fiction.security.permissions import Permission, PermissionPolicy
from fiction.security.redaction import Redaction
from fiction.security.secrets import SecretStore


def test_redaction_masks_tokens_passwords_otp_and_email():
    text = (
        "Authorization: Bearer abc.def.ghi "
        "password=hunter2 api_key=sk-live-12345 "
        "otp 654321 contact user@example.com"
    )

    redacted = Redaction.redact(text)

    assert "abc.def.ghi" not in redacted
    assert "hunter2" not in redacted
    assert "sk-live-12345" not in redacted
    assert "654321" not in redacted
    assert "user@example.com" not in redacted
    assert "[REDACTED]" in redacted


def test_redaction_mapping_is_recursive_and_case_insensitive():
    data = {
        "token": "plain-token",
        "nested": {
            "PASSWORD": "hunter2",
            "note": "reach me at a@example.com",
            "items": [{"secret": "s3cr3t", "count": 2}],
        },
    }

    redacted = Redaction.redact_mapping(data)

    assert redacted["token"] == "[REDACTED]"
    assert redacted["nested"]["PASSWORD"] == "[REDACTED]"
    assert redacted["nested"]["items"][0]["secret"] == "[REDACTED]"
    assert redacted["nested"]["items"][0]["count"] == 2
    assert "a@example.com" not in redacted["nested"]["note"]


def test_secret_store_require_raises_and_repr_hides_values():
    store = SecretStore({"API_KEY": "super-secret-value"})

    assert store.get("API_KEY") == "super-secret-value"
    assert store.require("API_KEY") == "super-secret-value"
    with pytest.raises(SecurityError):
        store.require("MISSING_KEY")

    assert "super-secret-value" not in repr(store)
    assert "super-secret-value" not in str(store)
    assert store.redacted() == {"API_KEY": "***"}


def test_permission_policy_default_deny_then_grant():
    policy = PermissionPolicy()

    with pytest.raises(SecurityError):
        policy.require(Permission.READ_STATE)

    policy.grant(Permission.READ_STATE)
    policy.require(Permission.READ_STATE)

    with pytest.raises(SecurityError):
        policy.require(Permission.NETWORK)

    policy.revoke(Permission.READ_STATE)
    with pytest.raises(SecurityError):
        policy.require(Permission.READ_STATE)


def test_audit_log_writes_jsonl_and_redacts(tmp_path):
    path = tmp_path / "audit.jsonl"
    audit = AuditLog(path)

    audit.record(
        "login",
        "tester",
        "success",
        detail={"password": "hunter2", "note": "otp 654321", "email": "a@example.com"},
    )
    audit.close()

    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["action"] == "login"
    assert entry["actor"] == "tester"
    assert entry["outcome"] == "success"
    assert entry["detail"]["password"] == "[REDACTED]"
    assert "hunter2" not in lines[0]
    assert "654321" not in lines[0]
    assert "a@example.com" not in lines[0]

    assert audit.entries()[0]["action"] == "login"


def test_audit_log_defaults_to_memory():
    audit = AuditLog()
    audit.record("action", "actor", "ok", detail={"token": "abc"})

    entries = audit.entries()
    assert len(entries) == 1
    assert entries[0]["detail"]["token"] == "[REDACTED]"


class _FlakyTransport(Transport):
    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0
        self.payloads: list[dict[str, Any]] = []

    async def send(self, payload: dict[str, Any]) -> bool:
        self.calls += 1
        self.payloads.append(payload)
        return self.calls > self.failures

    async def close(self) -> None:
        return None


def test_retry_succeeds_after_two_failures():
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    transport = _FlakyTransport(failures=2)
    policy = RetryPolicy(max_attempts=5, base_delay=1.0, max_delay=30.0, sleep=fake_sleep)

    assert asyncio.run(send_with_retry(transport, {"event": "x"}, policy)) is True
    assert transport.calls == 3
    assert sleeps == [1.0, 2.0]


def test_retry_gives_up_after_max_attempts():
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    transport = _FlakyTransport(failures=99)
    policy = RetryPolicy(max_attempts=3, base_delay=1.0, max_delay=30.0, sleep=fake_sleep)

    assert asyncio.run(send_with_retry(transport, {"event": "x"}, policy)) is False
    assert transport.calls == 3
    assert sleeps == [1.0, 2.0]


def test_notifications_dedup_and_redact_payload():
    transport = _FlakyTransport(failures=0)
    service = NotificationService(transport, dedup_window=60.0)
    event = Event(
        name="auth.required",
        payload={"token": "plain-token", "email": "a@example.com"},
        source="unit",
    )

    assert asyncio.run(service.notify(event)) is True
    assert asyncio.run(service.notify(event)) is False
    assert len(transport.payloads) == 1

    message = transport.payloads[0]["message"]
    assert "plain-token" not in message
    assert "a@example.com" not in message
    assert "auth.required" in message


def test_notifications_without_transport_returns_false():
    service = NotificationService(None)
    event = Event(name="auth.required", payload={"x": 1}, source="unit")

    assert asyncio.run(service.notify(event)) is False


def test_ssh_gateway_rejects_unknown_host_with_strict_policy():
    gateway = SSHGateway("unknown.example", host_key_policy="strict")

    with pytest.raises(SecurityError):
        gateway.connect()

    assert not hasattr(gateway, "run_command")
    assert not hasattr(gateway, "execute")


def test_ssh_gateway_rejects_unknown_host_for_non_strict_policy():
    gateway = SSHGateway("unknown.example", host_key_policy="accept-new")

    with pytest.raises(SecurityError):
        gateway.connect()


def test_ssh_gateway_trusted_host_and_fixed_payloads(monkeypatch):
    monkeypatch.setattr(
        "fiction.communication.ssh_gateway.shutil.which",
        lambda _name: "/usr/bin/ssh",
    )
    sent: list[dict[str, Any]] = []

    def _send(payload: dict[str, Any]) -> bool:
        sent.append(payload)
        return True

    gateway = SSHGateway(
        "trusted.example",
        known_hosts={"trusted.example"},
        sender=_send,
    )

    gateway.connect()

    assert gateway.send({"message": "hello"}) is True
    assert sent == [{"message": "hello"}]
    with pytest.raises(SecurityError):
        gateway.send({"command": "rm -rf /"})

    gateway.close()
    assert gateway.send({"message": "after close"}) is False
