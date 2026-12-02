# Configuration

Defaults live in `config/default.yaml`. Load them with:

```python
from fiction.core.config import FictionConfig

config = FictionConfig.load()              # defaults only
config = FictionConfig.load("my.yaml")     # defaults + file
config.get("monitoring.poll_interval", 5)  # dotted lookup
```

The loader supports JSON and a deliberately small YAML subset: nested mappings
by indentation, scalars, inline lists, `- ` lists, and `#` comments. This keeps
the core dependency-free; if you need full YAML, convert your file to JSON.

## Environment overrides

Any value can be overridden without editing files:

```
FICTION_<SECTION>_<KEY>=value
FICTION_MONITORING_POLL_INTERVAL=10
FICTION_STORAGE_PATH=/tmp/fiction.db
FICTION_SECURITY_AUDIT_ENABLED=false
```

Values are coerced to `bool`, `int`, or `float` when they look like one.

## Sections

| Section | Keys | Purpose |
| --- | --- | --- |
| `runtime` | `name`, `log_level`, `shutdown_timeout`, `event_queue_size` | Core identity and event bus bounds |
| `logging` | `level`, `file`, `max_bytes`, `backups` | Log destination and rotation |
| `monitoring` | `poll_interval`, `max_backoff`, `dedup_window`, `adaptive` | Session polling behaviour |
| `storage` | `path`, `enabled`, `event_retention` | SQLite location and retention |
| `security` | `permission_mode`, `audit_enabled`, `redact_logs`, `ssh_host_key_policy` | Default-deny permissions, auditing |
| `workflows` | `max_concurrent`, `default_timeout`, `max_retries`, `recovery_backoff` | Execution limits |
| `communication` | `enabled`, `notification_dedup_window`, `retry_attempts`, `retry_backoff` | Outbound adapters |

## Secrets

Secrets are **not** configuration values. They are read from the environment at
use time by `fiction.security.secrets.SecretStore`, and are never written to
disk or included in `repr`/logs. The `${VAR}` style is intentionally not
supported in config files.
