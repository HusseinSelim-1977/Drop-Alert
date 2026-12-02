from __future__ import annotations

import shutil
from collections.abc import Callable
from typing import Any

from fiction.core.exceptions import SecurityError

_ALLOWED_PAYLOAD_KEYS = {"type", "message", "event", "timestamp"}


class SSHGateway:
    """SSH gateway for delivering fixed notification payloads.

    This deliberately exposes no remote command execution API. Host key policy
    defaults to ``strict``: unknown hosts are always refused unless explicitly
    present in the configured known-host set.
    """

    _ALLOWED_POLICIES = {"strict", "accept-new"}

    def __init__(
        self,
        host: str,
        user: str | None = None,
        *,
        host_key_policy: str = "strict",
        known_hosts: set[str] | None = None,
        sender: Callable[[dict[str, Any]], bool] | None = None,
    ) -> None:
        self.host = host
        self.user = user
        self.host_key_policy = host_key_policy
        self._known_hosts: set[str] = set(known_hosts or ())
        self._sender = sender
        self._connected = False

    @property
    def target(self) -> str:
        return f"{self.user}@{self.host}" if self.user else self.host

    def trust_host_key(self, host_key: str) -> None:
        self._known_hosts.add(host_key)

    def _verify_host(self) -> None:
        if self.host_key_policy not in self._ALLOWED_POLICIES:
            raise SecurityError(f"Unsupported host key policy: {self.host_key_policy!r}")
        if self.host not in self._known_hosts:
            raise SecurityError(f"Unknown SSH host key for {self.host!r}; refusing connection")

    def connect(self) -> None:
        self._verify_host()
        if shutil.which("ssh") is None:
            raise SecurityError("ssh binary is not available")
        self._connected = True

    def send(self, payload: dict[str, Any]) -> bool:
        if not self._connected:
            return False
        if not isinstance(payload, dict):
            raise SecurityError("SSH payload must be a mapping")
        unexpected = set(payload) - _ALLOWED_PAYLOAD_KEYS
        if unexpected:
            raise SecurityError(f"Unsupported SSH payload keys: {sorted(unexpected)!r}")
        if self._sender is None:
            # No delivery mechanism configured; do not fake success.
            return False
        return bool(self._sender(payload))

    def close(self) -> None:
        self._connected = False
