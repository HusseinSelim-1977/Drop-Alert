"""Allow ``python -m fiction``."""

from __future__ import annotations

from fiction.cli import main

if __name__ == "__main__":  # pragma: no cover - module entry point
    raise SystemExit(main())
