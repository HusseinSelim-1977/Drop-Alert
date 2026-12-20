"""Size-and-age rotated logs with secret redaction."""

from __future__ import annotations

import gzip
import logging
import os
import re
import shutil
from logging.handlers import RotatingFileHandler
from pathlib import Path

_PATTERNS = [
    (re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE), "Bearer [REDACTED]"),
    (
        re.compile(
            r"\b(?:password|passwd|pwd|api[_-]?key|token|secret|otp|captcha)\b\s*[:=]\s*\S+",
            re.IGNORECASE,
        ),
        "[REDACTED]",
    ),
    (re.compile(r"\b\d{6}\b"), "[REDACTED-OTP]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED-EMAIL]"),
]


def redact(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class RedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        if isinstance(record.args, dict):
            record.args = {
                k: redact(v) if isinstance(v, str) else v for k, v in record.args.items()
            }
        elif isinstance(record.args, tuple):
            record.args = tuple(redact(arg) if isinstance(arg, str) else arg for arg in record.args)
        return True


class CompressingRotatingFileHandler(RotatingFileHandler):
    """Rotate by size, compress the previous file, and cap retained files."""

    def doRollover(self) -> None:
        if self.stream:
            self.stream.close()
            self.stream = None
        if self.backupCount > 0:
            for index in range(self.backupCount - 1, 0, -1):
                source = f"{self.baseFilename}.{index}.gz"
                target = f"{self.baseFilename}.{index + 1}.gz"
                if os.path.exists(source):
                    if index + 1 > self.backupCount:
                        os.remove(source)
                    else:
                        os.replace(source, target)
            if os.path.exists(self.baseFilename):
                with open(self.baseFilename, "rb") as log_source, gzip.open(
                    f"{self.baseFilename}.1.gz", "wb"
                ) as log_target:
                    shutil.copyfileobj(log_source, log_target)
                os.remove(self.baseFilename)
        elif os.path.exists(self.baseFilename):
            os.remove(self.baseFilename)
        if not self.delay:
            self.stream = self._open()


def configure_logging(
    log_dir: str,
    level: str = "INFO",
    max_bytes: int = 5_000_000,
    backup_count: int = 5,
    console: bool = True,
) -> Path:
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    path = Path(log_dir) / "drop_alert.log"
    handler = CompressingRotatingFileHandler(
        str(path), maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
    )
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    handler.setFormatter(formatter)
    handler.addFilter(RedactionFilter())
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    for existing in list(root.handlers):
        if isinstance(existing, CompressingRotatingFileHandler) or (
            isinstance(existing, logging.StreamHandler)
            and not isinstance(existing, logging.FileHandler)
        ):
            root.removeHandler(existing)
            if isinstance(existing, CompressingRotatingFileHandler):
                existing.close()
    root.addHandler(handler)
    if console:
        stream = logging.StreamHandler()
        stream.setFormatter(formatter)
        stream.addFilter(RedactionFilter())
        root.addHandler(stream)
    return path
