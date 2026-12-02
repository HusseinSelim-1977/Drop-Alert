"""Fiction: lightweight, event-driven, plugin-based automation platform.

The package is intentionally dependency-free at its core. Optional features
(browser automation, vision, local AI, GUI) live behind optional install groups
and must never be required for the deterministic core to run.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0"
