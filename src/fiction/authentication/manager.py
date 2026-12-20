"""Coordinate a user-driven authentication challenge.

The manager never sees credentials or one-time codes.  It publishes the need
for action, waits for an injected resolver to report completion, and fails
with :class:`WorkflowError` when the user does not respond in time.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from typing import Any

from fiction.core.exceptions import WorkflowError
from fiction.models.events import Event

from .challenge_detector import Challenge


async def _publish(bus: Any, event: Event) -> None:
    publisher = getattr(bus, "publish", None) or getattr(bus, "emit", None)
    if publisher is None:
        return
    result = publisher(event)
    if inspect.isawaitable(result):
        await result


class AuthenticationManager:
    """Ask the user to solve a challenge and wait for their action."""

    def __init__(
        self,
        bus: Any,
        resolver: Callable[[Challenge], Awaitable[bool] | bool] | None = None,
        timeout: float = 300.0,
    ) -> None:
        if not (timeout > 0):
            raise ValueError("timeout must be positive")
        self.bus = bus
        self.resolver = resolver
        self.timeout = float(timeout)

    async def handle(
        self,
        challenge: Challenge | str,
        session_id: str = "",
        application: str = "",
    ) -> bool:
        """Publish an action request and await the resolver.

        Returns the resolver's boolean result.  A timeout raises
        :class:`WorkflowError` rather than hanging the workflow engine.
        """

        if isinstance(challenge, str):
            kind = challenge.strip()
            if not kind:
                raise WorkflowError("challenge kind must not be empty")
            challenge = Challenge(kind=kind)
        if not isinstance(challenge, Challenge):
            raise WorkflowError("challenge must be a Challenge or a challenge kind")

        await _publish(
            self.bus,
            Event(
                "session.authentication_required",
                {
                    "kind": challenge.kind,
                    "requires_user_action": challenge.requires_user_action,
                    "session_id": session_id,
                    "application": application,
                },
            ),
        )

        resolver = self.resolver
        if resolver is None:
            raise WorkflowError("authentication required but no resolver is configured")

        try:
            result = await asyncio.wait_for(
                self._invoke_resolver(resolver, challenge), timeout=self.timeout
            )
        except TimeoutError as exc:
            raise WorkflowError(
                f"authentication timed out after {self.timeout:g}s "
                f"waiting for user action ({challenge.kind})"
            ) from exc
        return bool(result)

    async def handle_challenge(
        self,
        challenge: Challenge | str,
        session_id: str = "",
        application: str = "",
    ) -> bool:
        """Alias for :meth:`handle`."""

        return await self.handle(challenge, session_id=session_id, application=application)

    async def authenticate(
        self,
        challenge: Challenge | str,
        session_id: str = "",
        application: str = "",
    ) -> bool:
        """Alias for :meth:`handle`."""

        return await self.handle(challenge, session_id=session_id, application=application)

    async def _invoke_resolver(
        self,
        resolver: Callable[[Challenge], Awaitable[bool] | bool],
        challenge: Challenge,
    ) -> bool:
        accepts_argument = True
        try:
            signature = inspect.signature(resolver)
        except (TypeError, ValueError):
            pass
        else:
            accepts_argument = any(
                parameter.kind
                in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.VAR_POSITIONAL,
                )
                for parameter in signature.parameters.values()
            )

        invoke: Any = resolver
        result = invoke(challenge) if accepts_argument else invoke()
        if inspect.isawaitable(result):
            result = await result
        return bool(result)


__all__ = ["AuthenticationManager"]
