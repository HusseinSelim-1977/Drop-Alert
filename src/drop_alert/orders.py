"""Outbound-only order feeds.

The service never opens an inbound port.  Orders are fetched with an HTTP GET
(or an optional external webhook relay that is polled by the service), and every
response can be authenticated with an HMAC over the raw body.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .errors import ErrorCode
from .models import AppSpec, Order


class OrderFeedError(RuntimeError):
    def __init__(self, code: ErrorCode, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(detail or code.name)


def verify_body_signature(raw: bytes, key: str, signature: str) -> bool:
    if not key or not signature:
        return True  # per-order signature is checked separately when present
    expected = hmac.new(key.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())


class HttpOrderSource:
    """Fetch orders from a third-party endpoint using outbound requests only."""

    def __init__(self, timeout: float = 15.0, opener: Any = None) -> None:
        self.timeout = timeout
        self._opener = opener or urllib.request.urlopen

    def fetch(self, app: AppSpec, order_key: str) -> Sequence[Order]:
        if not app.poll_url:
            return []
        parsed = urllib.parse.urlsplit(app.poll_url)
        if parsed.scheme not in {"http", "https"} or (
            parsed.scheme != "https" and parsed.hostname not in {"127.0.0.1", "localhost"}
        ):
            raise OrderFeedError(ErrorCode.ORDER_INVALID, "order URL must use HTTPS")
        query = urllib.parse.urlencode({"application_id": app.app_id})
        separator = "&" if "?" in app.poll_url else "?"
        request = urllib.request.Request(
            app.poll_url + separator + query,
            headers={
                "Accept": "application/json",
                "X-Order-Key": order_key,
                "User-Agent": "Drop-Alert/0.1",
            },
            method="GET",
        )
        try:
            with self._opener(request, timeout=self.timeout) as response:
                raw = response.read(2_000_000)
                signature = response.headers.get("X-Signature", "")
        except urllib.error.HTTPError as exc:
            if exc.code in {401, 403}:
                raise OrderFeedError(ErrorCode.ORDER_SIGNATURE_INVALID, "order key rejected") from exc
            raise OrderFeedError(ErrorCode.ORDER_INVALID, f"order feed HTTP {exc.code}") from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise OrderFeedError(ErrorCode.ORDER_INVALID, "order feed unreachable") from exc
        if not verify_body_signature(raw, order_key, signature):
            raise OrderFeedError(ErrorCode.ORDER_SIGNATURE_INVALID, "body signature mismatch")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise OrderFeedError(ErrorCode.ORDER_INVALID, "order feed is not valid JSON") from exc
        if isinstance(data, Mapping):
            items = data.get("orders", [])
        elif isinstance(data, list):
            items = data
        else:
            raise OrderFeedError(ErrorCode.ORDER_INVALID, "order feed has the wrong shape")
        if not isinstance(items, list) or len(items) > 500:
            raise OrderFeedError(ErrorCode.ORDER_INVALID, "order list is invalid")
        orders: list[Order] = []
        for item in items:
            if not isinstance(item, Mapping):
                raise OrderFeedError(ErrorCode.ORDER_INVALID, "order entry is not an object")
            try:
                order = Order.from_mapping(item, application_id=app.app_id)
            except ValueError as exc:
                raise OrderFeedError(ErrorCode.ORDER_INVALID, str(exc)) from exc
            if order.application_id != app.app_id:
                raise OrderFeedError(ErrorCode.ORDER_INVALID, "order application does not match")
            if order.signature and not order.verify_hmac(order_key):
                raise OrderFeedError(ErrorCode.ORDER_SIGNATURE_INVALID, "order HMAC mismatch")
            orders.append(order)
        return orders


class StaticOrderSource:
    """Test/development source that returns already-parsed orders."""

    def __init__(self, orders: Iterable[Order]) -> None:
        self.orders = list(orders)

    def fetch(self, app: AppSpec, order_key: str) -> Sequence[Order]:
        return [order for order in self.orders if order.application_id == app.app_id]
