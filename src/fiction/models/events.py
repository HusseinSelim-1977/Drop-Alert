"""Immutable event objects used by the fiction event bus."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class Event:
    """A named occurrence carrying a small, arbitrary payload."""

    name: str
    payload: dict[str, Any] = field(default_factory=dict)
    source: str = ""
    timestamp: float = field(default_factory=time.time)

    @classmethod
    def create(cls, name: str, **payload: Any) -> Event:
        """Build an event from keyword arguments."""
        return cls(name=name, payload=dict(payload))
