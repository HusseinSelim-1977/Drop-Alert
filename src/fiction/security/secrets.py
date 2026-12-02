from __future__ import annotations

import os
from collections.abc import Mapping

from fiction.core.exceptions import SecurityError


class SecretStore:
    """Read secrets from environment or injected mapping.

    Secrets are never read from disk plaintext by this class and never exposed
    through repr/str.
    """

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        self._env: Mapping[str, str] = env if env is not None else os.environ

    def get(self, name: str) -> str | None:
        value = self._env.get(name)
        if value is None:
            return None
        return str(value)

    def require(self, name: str) -> str:
        value = self.get(name)
        if value is None or value == "":
            raise SecurityError(f"Required secret '{name}' is missing")
        return value

    def redacted(self) -> dict[str, str]:
        return {str(k): "***" for k in self._env}

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(keys={sorted(str(k) for k in self._env)!r})"

    def __str__(self) -> str:
        return self.__repr__()
