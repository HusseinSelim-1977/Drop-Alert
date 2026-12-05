from __future__ import annotations

import os
import threading
import time

import pytest
from cryptography.exceptions import InvalidTag

from drop_alert.errors import ErrorCode
from drop_alert.models import ChallengeKind, DeliveryResult, Order, Role
from drop_alert.secrets import SecretBox
from drop_alert.store import Store


def make_store(tmp_path) -> Store:
    return Store(str(tmp_path / "db.sqlite3"))


def test_order_idempotency_survives_restart(tmp_path):
    path = str(tmp_path / "db.sqlite3")
    store = Store(path)
    order = Order("order-1", "demo", "buyer-1", 10, True)
    order.validate()
    assert store.enqueue_order(order) == "new"
    assert store.enqueue_order(order) == "duplicate"
    store.finish_order("order-1", DeliveryResult.delivered())
    store.close()
    again = Store(path)
    assert again.enqueue_order(order) == "terminal"
    again.close()


def test_interrupted_delivery_is_not_retried(tmp_path):
    store = make_store(tmp_path)
    order = Order("order-2", "demo", "buyer", 1, True)
    order.validate()
    store.enqueue_order(order)
    assert store.claim_order("order-2") is True
    assert store.recover_interrupted() == ["order-2"]
    assert store.orders(order_id="order-2")[0]["status"] == "NEEDS_REVIEW"
    assert store.claim_order("order-2") is False


def test_recover_closes_order_waiting_on_human(tmp_path):
    store = make_store(tmp_path)
    order = Order("order-h", "demo", "buyer", 1, True)
    order.validate()
    store.enqueue_order(order)
    assert store.claim_order("order-h") is True
    store.finish_order("order-h", DeliveryResult.needs_human(ErrorCode.OTP_REQUIRED, "otp"))
    challenge = store.create_challenge(
        "order-h", "demo", ChallengeKind.OTP, "code", time.time() + 60
    )
    assert store.recover_interrupted() == ["order-h"]
    assert store.orders(order_id="order-h")[0]["status"] == "NEEDS_REVIEW"
    assert store.get_challenge(challenge)["status"] == "expired"
    assert store.claim_order("order-h") is False


def test_concurrent_enqueue_creates_a_single_order(tmp_path):
    store = make_store(tmp_path)
    order = Order("order-c", "demo", "buyer", 1, True)
    order.validate()
    results: list[str] = []
    barrier = threading.Barrier(8)

    def enqueue() -> None:
        barrier.wait()
        results.append(store.enqueue_order(order))

    threads = [threading.Thread(target=enqueue) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count("new") == 1
    assert len(store.orders(order_id="order-c")) == 1


def test_challenges_expire(tmp_path):
    store = make_store(tmp_path)
    challenge = store.create_challenge(
        "o", "app", ChallengeKind.OTP, "code", expires_at=time.time() - 1
    )
    expired = store.expire_challenges()
    assert [row["id"] for row in expired] == [challenge]
    assert store.pending_challenges() == []


def test_users_roles_and_invites(tmp_path):
    store = make_store(tmp_path)
    store.add_user(1, Role.OWNER, "owner")
    store.add_user(2, Role.VIEWER, "viewer")
    assert store.get_user(1).role == Role.OWNER
    store.create_invite("abc", Role.ADMIN, 1, time.time() + 60)
    assert store.consume_invite("abc", 3) == Role.ADMIN
    assert store.consume_invite("abc", 4) is None


def test_encrypted_secret_roundtrip_and_tamper():
    box = SecretBox(os.urandom(32))
    token = "123456:abcdefghijklmnopqrstuvwxyz"
    ciphertext = box.encrypt(token)
    assert token.encode() not in ciphertext
    assert box.decrypt(ciphertext) == token
    with pytest.raises(InvalidTag):
        box.decrypt(ciphertext[:-1] + bytes([ciphertext[-1] ^ 1]))


def test_alert_queue_persists(tmp_path):
    store = make_store(tmp_path)
    store.enqueue_alert({"text": "queued"})
    assert len(store.pending_alerts()) == 1
    store.mark_alert_sent(store.pending_alerts()[0]["id"])
    assert store.pending_alerts() == []


def test_no_plaintext_secret_in_database_file(tmp_path):
    store = make_store(tmp_path)
    box = SecretBox(os.urandom(32))
    secret = "very-secret-order-key-value"
    store.save_order_key("demo", box.encrypt(secret))
    raw = (tmp_path / "db.sqlite3").read_bytes()
    assert secret.encode() not in raw
    assert store.load_order_key("demo")
