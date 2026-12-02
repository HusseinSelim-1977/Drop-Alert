"""Generic keyed capability registry."""

from __future__ import annotations

from typing import Generic, TypeVar

T = TypeVar("T")


class Registry(Generic[T]):
    """Store capabilities under unique string keys."""

    def __init__(self) -> None:
        self._items: dict[str, T] = {}

    def register(self, key: str, obj: T) -> T:
        """Register ``obj`` under ``key``; duplicate keys are rejected."""
        if not isinstance(key, str) or not key:
            raise ValueError("registry key must be a non-empty string")
        if key in self._items:
            raise ValueError(f"key already registered: {key!r}")
        self._items[key] = obj
        return obj

    def get(self, key: str) -> T:
        """Return the object registered under ``key``."""
        return self._items[key]

    def all(self) -> dict[str, T]:
        """Return a shallow copy of every registration."""
        return dict(self._items)

    def __contains__(self, key: object) -> bool:
        return key in self._items

    def __len__(self) -> int:
        return len(self._items)

    def unregister(self, key: str) -> T:
        """Remove and return a registration."""
        return self._items.pop(key)
