"""AES-GCM encryption for credentials and the Telegram bot token.

The key is supplied through ``DROP_ALERT_MASTER_KEY`` (base64, 32 bytes) or
``DROP_ALERT_KEY_FILE``.  It is never read from, written to, or stored beside the
database.  A new random 96-bit nonce is generated for every encryption.
"""

from __future__ import annotations

import base64
import os
import secrets
from pathlib import Path

from .errors import DropAlertError, ErrorCode

try:  # imported lazily at class use time as well; this keeps --help usable
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except Exception:  # noqa: BLE001 - optional until secrets are used
    AESGCM = None  # type: ignore[assignment, misc]

KEY_ENV = "DROP_ALERT_MASTER_KEY"
KEY_FILE_ENV = "DROP_ALERT_KEY_FILE"


def _decode_key(raw: str) -> bytes:
    raw = raw.strip()
    try:
        key = base64.b64decode(raw, validate=True)
        if len(key) == 32:
            return key
    except Exception:  # noqa: BLE001
        pass
    try:
        key = bytes.fromhex(raw)
        if len(key) == 32:
            return key
    except ValueError:
        pass
    if len(raw.encode("utf-8")) == 32:
        return raw.encode("utf-8")
    raise DropAlertError(ErrorCode.SECRET_STORE_ERROR, "master key must be 32 bytes")


def load_key() -> bytes:
    raw = os.environ.get(KEY_ENV, "")
    if raw:
        return _decode_key(raw)
    key_file = os.environ.get(KEY_FILE_ENV, "")
    if key_file:
        path = Path(os.path.expanduser(key_file))
        try:
            raw = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise DropAlertError(ErrorCode.SECRET_STORE_ERROR, "cannot read key file") from exc
        return _decode_key(raw)
    raise DropAlertError(
        ErrorCode.SECRET_STORE_ERROR,
        "set DROP_ALERT_MASTER_KEY or DROP_ALERT_KEY_FILE",
    )


def generate_key() -> str:
    return base64.b64encode(secrets.token_bytes(32)).decode("ascii")


class SecretBox:
    def __init__(self, key: bytes | None = None) -> None:
        self._key = load_key() if key is None else key
        if len(self._key) != 32:
            raise DropAlertError(ErrorCode.SECRET_STORE_ERROR, "master key must be 32 bytes")
        if AESGCM is None:
            raise DropAlertError(
                ErrorCode.SECRET_STORE_ERROR,
                "cryptography is required for encrypted secrets",
            )
        self._aead = AESGCM(self._key)

    def encrypt(self, plaintext: str) -> bytes:
        nonce = os.urandom(12)
        return b"DA1" + nonce + self._aead.encrypt(nonce, plaintext.encode("utf-8"), b"drop-alert")

    def decrypt(self, ciphertext: bytes) -> str:
        if not ciphertext.startswith(b"DA1") or len(ciphertext) < 15:
            raise DropAlertError(ErrorCode.SECRET_STORE_ERROR, "invalid ciphertext")
        nonce = ciphertext[3:15]
        return self._aead.decrypt(nonce, ciphertext[15:], b"drop-alert").decode("utf-8")
