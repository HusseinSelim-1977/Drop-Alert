"""Periodic job scheduling with injectable sleep and clock for tests."""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

JobCallable = Callable[[], Awaitable[None]]
SleepCallable = Callable[[float], Any]


@dataclass
class _Job:
    name: str
    interval: float
    fn: JobCallable
    next_run: float | None = None
    task: asyncio.Task[None] | None = field(default=None)


class Scheduler:
    """Run registered coroutine functions every ``interval`` seconds."""

    def __init__(
        self,
        sleep: SleepCallable | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._sleep = sleep or asyncio.sleep
        self._clock = clock or time.monotonic
        self._jobs: dict[str, _Job] = {}
        self._running = False

    @property
    def running(self) -> bool:
        """Whether the scheduler is currently running."""
        return self._running

    def every(self, name: str, interval: float, fn: JobCallable) -> Scheduler:
        """Register ``fn`` to run every ``interval`` seconds."""
        if not isinstance(name, str) or not name:
            raise ValueError("job name must be a non-empty string")
        if (
            not isinstance(interval, (int, float))
            or isinstance(interval, bool)
            or not math.isfinite(interval)
            or interval <= 0
        ):
            raise ValueError("interval must be a finite number greater than zero")
        if not callable(fn):
            raise TypeError("fn must be callable")
        if name in self._jobs:
            raise ValueError(f"job already registered: {name!r}")
        next_run = self._clock() + interval if self._running else None
        job = _Job(name=name, interval=interval, fn=fn, next_run=next_run)
        self._jobs[name] = job
        if self._running:
            self._start_job(job)
        return self

    def start(self) -> Scheduler:
        """Start every registered job. Safe to call repeatedly."""
        if self._running:
            return self
        self._running = True
        now = self._clock()
        for job in self._jobs.values():
            job.next_run = now + job.interval
            self._start_job(job)
        return self

    def stop(self) -> Scheduler:
        """Stop scheduling and cancel job tasks. Safe to call repeatedly."""
        if not self._running:
            return self
        self._running = False
        for job in self._jobs.values():
            task = job.task
            if task is not None and not task.done():
                task.cancel()
        return self

    async def join(self) -> None:
        """Wait for cancelled job tasks to finish (call after :meth:`stop`)."""
        tasks = [
            job.task
            for job in self._jobs.values()
            if job.task is not None and not job.task.done()
        ]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _start_job(self, job: _Job) -> None:
        if job.task is not None and not job.task.done() and not job.task.cancelling():
            return
        job.task = asyncio.create_task(self._run_job(job), name=f"fiction-scheduler:{job.name}")

    async def _run_job(self, job: _Job) -> None:
        current = asyncio.current_task()
        try:
            while self._running and self._jobs.get(job.name) is job:
                if job.next_run is None:
                    job.next_run = self._clock() + job.interval
                delay = job.next_run - self._clock()
                if delay > 0:
                    outcome = self._sleep(delay)
                    if inspect.isawaitable(outcome):
                        await outcome
                if not self._running or self._jobs.get(job.name) is not job:
                    break
                job.next_run = self._clock() + job.interval
                try:
                    result = job.fn()
                    if inspect.isawaitable(result):
                        await result
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Scheduled job %r failed", job.name)
        except asyncio.CancelledError:
            pass
        finally:
            if job.task is current:
                job.task = None
