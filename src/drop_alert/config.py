"""Configuration loading.

Configuration is deliberately boring: a JSON file plus environment overrides.
No YAML dependency is needed, and no secret belongs in this file.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import DropAlertError, ErrorCode
from .models import AppSpec

DEFAULT_CONFIG_FILES = (
    "config/drop_alert.json",
    "/etc/drop-alert/config.json",
)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _expand(value: str) -> str:
    return os.path.expanduser(os.path.expandvars(value))


@dataclass
class Settings:
    data_dir: str = "/var/lib/drop-alert"
    log_dir: str = "/var/log/drop-alert"
    db_path: str = ""
    timezone: str = "UTC"
    deliver_timeout_seconds: float = 30.0
    challenge_timeout_seconds: int = 900
    health_interval_seconds: int = 60
    alert_flush_seconds: int = 15
    telegram_poll_timeout: int = 25
    owner_telegram_id: int = 0
    telegram_channel_id: str = ""
    telegram_token_env: str = "DROP_ALERT_TELEGRAM_TOKEN"
    master_key_env: str = "DROP_ALERT_MASTER_KEY"
    master_key_file_env: str = "DROP_ALERT_KEY_FILE"
    host_min_ram_mb: int = 4096
    host_min_disk_gb: int = 25
    host_min_cpus: int = 2
    log_max_bytes: int = 5_000_000
    log_backup_count: int = 5
    alert_mode: str = "all"
    redroid_runtime: str = "docker"
    redroid_image: str = "redroid/redroid:11.0.0-latest"
    adb_host: str = "127.0.0.1"
    adb_base_port: int = 5555
    max_concurrent_containers: int = 1
    applications: list[AppSpec] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.data_dir = _expand(self.data_dir)
        self.log_dir = _expand(self.log_dir)
        if not self.db_path:
            self.db_path = str(Path(self.data_dir) / "drop_alert.sqlite3")
        else:
            self.db_path = _expand(self.db_path)
        if self.alert_mode not in {"all", "failures"}:
            raise ValueError("alert_mode must be 'all' or 'failures'")
        if self.deliver_timeout_seconds <= 0:
            raise ValueError("deliver_timeout_seconds must be positive")
        if self.max_concurrent_containers < 1:
            raise ValueError("max_concurrent_containers must be at least 1")

    @property
    def apps(self) -> dict[str, AppSpec]:
        return {app.app_id: app for app in self.applications}

    def app(self, app_id: str) -> AppSpec:
        try:
            return self.apps[app_id]
        except KeyError as exc:
            raise DropAlertError(ErrorCode.CONFIGURATION_ERROR, "unknown application") from exc

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> Settings:
        values = dict(data)
        apps: list[AppSpec] = []
        for item in values.pop("applications", []) or []:
            if not isinstance(item, Mapping):
                raise ValueError("each application must be an object")
            app = AppSpec(
                app_id=str(item.get("app_id") or item.get("id") or ""),
                name=str(item.get("name") or ""),
                package=str(item.get("package") or ""),
                automation=str(item.get("automation") or ""),
                poll_url=str(item.get("poll_url") or ""),
                idle_seconds=int(item.get("idle_seconds", 300)),
                cpu_limit=float(item.get("cpu_limit", 1.5)),
                memory_mb=int(item.get("memory_mb", 1536)),
                enabled=bool(item.get("enabled", True)),
                image=str(item.get("image") or "redroid/redroid:11.0.0-latest"),
                active_poll_seconds=int(item.get("active_poll_seconds", 5)),
                idle_poll_seconds=int(item.get("idle_poll_seconds", 60)),
                version=str(item.get("version") or "1"),
            )
            app.validate()
            apps.append(app)
        allowed = set(cls.__dataclass_fields__) - {"raw", "applications"}
        unknown = set(values) - allowed
        if unknown:
            raise ValueError("unknown configuration keys: " + ", ".join(sorted(unknown)))
        settings = cls(applications=apps, raw=dict(data), **values)
        return settings

    @classmethod
    def load(cls, path: str | None = None) -> Settings:
        env_path = os.environ.get("DROP_ALERT_CONFIG")
        explicit = path or env_path
        if path is None and env_path:
            path = env_path
        selected: Path | None = None
        candidates = [path] if path else list(DEFAULT_CONFIG_FILES)
        for candidate in candidates:
            if not candidate:
                continue
            expanded = Path(_expand(str(candidate)))
            if expanded.is_file():
                selected = expanded
                break
            if explicit:
                raise DropAlertError(ErrorCode.CONFIGURATION_ERROR, f"config not found: {expanded}")
        data: dict[str, Any] = {}
        if selected is not None:
            try:
                data = json.loads(selected.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise DropAlertError(ErrorCode.CONFIGURATION_ERROR, "cannot read config") from exc
            if not isinstance(data, dict):
                raise DropAlertError(ErrorCode.CONFIGURATION_ERROR, "config root must be an object")
        # Only non-secret operational values can be overridden from the environment.
        overrides = {
            "data_dir": os.environ.get("DROP_ALERT_DATA_DIR"),
            "log_dir": os.environ.get("DROP_ALERT_LOG_DIR"),
            "db_path": os.environ.get("DROP_ALERT_DB"),
            "alert_mode": os.environ.get("DROP_ALERT_ALERT_MODE"),
            "redroid_runtime": os.environ.get("DROP_ALERT_RUNTIME"),
            "redroid_image": os.environ.get("DROP_ALERT_REDROID_IMAGE"),
            "max_concurrent_containers": os.environ.get("DROP_ALERT_MAX_CONTAINERS"),
        }
        try:
            for key, value in overrides.items():
                if value:
                    data[key] = int(value) if key == "max_concurrent_containers" else value
            return cls.from_mapping(data)
        except (TypeError, ValueError) as exc:
            raise DropAlertError(ErrorCode.CONFIGURATION_ERROR, "invalid configuration") from exc

    def ensure_directories(self) -> None:
        Path(self.data_dir).mkdir(parents=True, exist_ok=True)
        Path(self.log_dir).mkdir(parents=True, exist_ok=True)
        os.chmod(self.data_dir, 0o750)
        os.chmod(self.log_dir, 0o750)
        # The database must never be inside the same directory as the key file.
        db_parent = Path(self.db_path).resolve().parent
        key_path = os.environ.get(self.master_key_file_env)
        if key_path and Path(key_path).resolve().parent == db_parent:
            raise DropAlertError(
                ErrorCode.SECRET_STORE_ERROR,
                "key file must not be beside the encrypted database",
            )
