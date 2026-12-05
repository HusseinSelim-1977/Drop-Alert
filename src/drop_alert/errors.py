"""Stable error numbers and plain-language messages.

Error numbers are part of the operator contract.  They are written to the
database, the console, the Telegram transaction messages and the audit log, so
they must never be reused for a different meaning.
"""

from __future__ import annotations

from enum import IntEnum


class ErrorCode(IntEnum):
    OK = 0
    INVALID_CREDENTIALS = 1001
    EXPIRED_SESSION = 1002
    APPLICATION_UI_CHANGED = 1003
    BUYER_NOT_FOUND = 1004
    INSUFFICIENT_BALANCE = 1005
    REDROID_START_FAILED = 1006
    BINDER_UNAVAILABLE = 1007
    IPV6_UNAVAILABLE = 1008
    DISK_FULL = 1009
    TELEGRAM_UNREACHABLE = 1010
    OTP_REQUIRED = 1011
    OTP_EXPIRED = 1012
    CAPTCHA_REQUIRED = 1013
    CAPTCHA_EXPIRED = 1014
    VGA_GPU_DETECTED = 1015
    PAGE_SIZE_UNSUPPORTED = 1016
    ASHMEM_MEMFD_UNAVAILABLE = 1017
    DMABUF_ION_UNAVAILABLE = 1018
    MODULE_LOAD_DENIED = 1019
    CONTAINER_RUNTIME_MISSING = 1020
    RESOURCE_LIMIT = 1021
    ORDER_INVALID = 1022
    ORDER_DUPLICATE = 1023
    ORDER_EXPIRED = 1024
    ORDER_NOT_CONFIRMED = 1025
    ORDER_SIGNATURE_INVALID = 1026
    DELIVERY_TIMEOUT = 1027
    DELIVERY_UNKNOWN = 1028
    DELIVERY_FAILED = 1029
    UNAUTHORIZED_USER = 1030
    RATE_LIMITED = 1031
    CONFIGURATION_ERROR = 1032
    SECRET_STORE_ERROR = 1033
    SSH_HOST_KEY_CHANGED = 1034
    SSH_AUTH_FAILED = 1035
    PREFLIGHT_FAILED = 1036
    APP_UNHEALTHY = 1037
    HUMAN_CHALLENGE_FAILED = 1038


MESSAGES = {
    ErrorCode.OK: "The transfer completed successfully.",
    ErrorCode.INVALID_CREDENTIALS: "The username or password was wrong, so login failed.",
    ErrorCode.EXPIRED_SESSION: "The seller session expired, so the application must be logged in again.",
    ErrorCode.APPLICATION_UI_CHANGED: "The application screen changed, so the automation stopped safely.",
    ErrorCode.BUYER_NOT_FOUND: "The buyer UserID could not be found in the application.",
    ErrorCode.INSUFFICIENT_BALANCE: "The seller account does not have enough tokens for this order.",
    ErrorCode.REDROID_START_FAILED: "The Redroid container did not start, so no tokens were sent.",
    ErrorCode.BINDER_UNAVAILABLE: "Binder or Binderfs is not available on this server.",
    ErrorCode.IPV6_UNAVAILABLE: "IPv6 is not available on this server.",
    ErrorCode.DISK_FULL: "The server disk is full, so the service stopped safely.",
    ErrorCode.TELEGRAM_UNREACHABLE: "Telegram could not be reached, so the alert was queued.",
    ErrorCode.OTP_REQUIRED: "A one-time password is required before the transfer can continue.",
    ErrorCode.OTP_EXPIRED: "The one-time password expired before it could be used.",
    ErrorCode.CAPTCHA_REQUIRED: "A captcha is required before the transfer can continue.",
    ErrorCode.CAPTCHA_EXPIRED: "The captcha challenge expired before it could be used.",
    ErrorCode.VGA_GPU_DETECTED: "A VGA, GPU, or display device was detected, which is forbidden.",
    ErrorCode.PAGE_SIZE_UNSUPPORTED: "The server does not use 4 KB memory pages.",
    ErrorCode.ASHMEM_MEMFD_UNAVAILABLE: "Neither ashmem nor memfd is available on this server.",
    ErrorCode.DMABUF_ION_UNAVAILABLE: "Neither DMA-BUF heaps nor ION is available on this server.",
    ErrorCode.MODULE_LOAD_DENIED: "The service is not allowed to load the required kernel modules.",
    ErrorCode.CONTAINER_RUNTIME_MISSING: "Docker or Podman is not installed or not usable.",
    ErrorCode.RESOURCE_LIMIT: "The server does not have the required CPU, memory, or disk.",
    ErrorCode.ORDER_INVALID: "The order was malformed or missing required fields.",
    ErrorCode.ORDER_DUPLICATE: "This order was already processed, so it was ignored.",
    ErrorCode.ORDER_EXPIRED: "The order expired before it could be processed.",
    ErrorCode.ORDER_NOT_CONFIRMED: "The third party has not confirmed this order yet.",
    ErrorCode.ORDER_SIGNATURE_INVALID: "The order signature was not valid, so the order was rejected.",
    ErrorCode.DELIVERY_TIMEOUT: "The transfer took longer than 30 seconds and needs human review.",
    ErrorCode.DELIVERY_UNKNOWN: "The application result was unclear, so the order needs human review.",
    ErrorCode.DELIVERY_FAILED: "The application reported that the transfer failed.",
    ErrorCode.UNAUTHORIZED_USER: "This Telegram user is not on the allowlist.",
    ErrorCode.RATE_LIMITED: "Too many commands were sent, so this command was ignored.",
    ErrorCode.CONFIGURATION_ERROR: "The configuration is invalid.",
    ErrorCode.SECRET_STORE_ERROR: "The encrypted secrets store could not be opened.",
    ErrorCode.SSH_HOST_KEY_CHANGED: "The SSH host key changed, so the connection was refused.",
    ErrorCode.SSH_AUTH_FAILED: "SSH authentication failed.",
    ErrorCode.PREFLIGHT_FAILED: "The server did not pass the compatibility check.",
    ErrorCode.APP_UNHEALTHY: "This application is paused because its automation is unhealthy.",
    ErrorCode.HUMAN_CHALLENGE_FAILED: "The security challenge answer was not accepted.",
}


def message(code: int | ErrorCode) -> str:
    """Return the one-sentence operator message for ``code``."""
    try:
        return MESSAGES[ErrorCode(code)]
    except (ValueError, KeyError):
        return "An unexpected error occurred, so the transaction needs review."


class DropAlertError(Exception):
    """Base exception carrying a stable error number."""

    def __init__(self, code: ErrorCode, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(message(code) if not detail else f"{message(code)} ({detail})")

    @property
    def code_number(self) -> int:
        return int(self.code)

    @property
    def plain_reason(self) -> str:
        return message(self.code)
