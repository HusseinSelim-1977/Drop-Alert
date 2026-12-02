"""Public monitoring facade.

The concrete implementation lives in :mod:`fiction.monitoring.session_monitor`;
this module keeps the conventional ``monitor`` import path stable.
"""

from __future__ import annotations

from .session_monitor import SessionMonitor

__all__ = ["SessionMonitor"]
