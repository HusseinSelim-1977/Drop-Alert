# Installation

## Requirements

- Python **3.11+** (developed on 3.14).
- Linux is the first-class platform. Arch Linux is the primary target; other
  distributions work through the same driver.
- No root privileges. No system services are required.

## Core install

```bash
git clone <repository> fiction
cd fiction
python -m pip install -e .
fiction version
```

The core has **no third-party runtime dependencies** (`dependencies = []` in
`pyproject.toml`). Everything the deterministic runtime needs is in the standard
library.

## Optional groups

Install only what you actually use:

```bash
python -m pip install -e ".[dev]"      # pytest, ruff, mypy
python -m pip install -e ".[browser]"  # Playwright (Phase 4)
python -m pip install -e ".[ai]"       # local AI adapters (Phase 8)
python -m pip install -e ".[gui]"      # PySide6 control center (Phase 9)
```

An optional group never becomes a core dependency, and a missing group never
blocks startup.

## Verify the environment

```bash
fiction doctor
```

This reports Python version, session protocol (`x11`/`wayland`), desktop,
distribution, and whether an accessibility bus is visible. On Wayland without
an accessibility bus, input and accessibility capabilities are reported as
unavailable — by design, rather than faked.

## Development checks

```bash
python scripts/development_check.py   # syntax, import, tests, lint summary
python -m pytest -q
python -m ruff check src tests
```

## Uninstall

```bash
python -m pip uninstall fiction
```

Configuration lives under your XDG data directory (`~/.local/share/fiction`)
unless overridden. Remove it manually if you want a clean slate.
