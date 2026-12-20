# ruff: noqa: E402
"""Unit coverage for the core runtime, events, config, and lifecycle."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from fiction.core.config import FictionConfig
from fiction.core.event_bus import EventBus
from fiction.core.lifecycle import Lifecycle
from fiction.core.registry import Registry
from fiction.core.runtime import Runtime
from fiction.core.scheduler import Scheduler
from fiction.core.task_manager import TaskManager
from fiction.models.events import Event


def test_event_ordering() -> None:
    async def scenario() -> None:
        bus = EventBus(maxsize=8)
        seen: list[int] = []

        async def handler(event: Event) -> None:
            seen.append(event.payload["n"])

        bus.subscribe("ordered", handler)
        await bus.start()
        for number in range(4):
            await bus.publish(Event.create("ordered", n=number))
        await bus.flush()
        await bus.stop()
        assert seen == [0, 1, 2, 3]

    asyncio.run(scenario())


def test_wildcard_delivery_and_unsubscribe() -> None:
    async def scenario() -> None:
        bus = EventBus()
        wildcard: list[str] = []
        named: list[str] = []

        async def on_wildcard(event: Event) -> None:
            wildcard.append(event.name)

        async def on_named(event: Event) -> None:
            named.append(event.name)

        unsubscribe = bus.subscribe("*", on_wildcard)
        bus.subscribe("tick", on_named)
        await bus.start()
        await bus.publish(Event.create("tick", n=1))
        await bus.flush()
        assert wildcard == ["tick"]
        assert named == ["tick"]

        unsubscribe()
        unsubscribe()
        await bus.publish(Event.create("tick", n=2))
        await bus.flush()
        assert wildcard == ["tick"]
        assert named == ["tick", "tick"]
        await bus.stop()

    asyncio.run(scenario())


def test_duplicate_suppression_window() -> None:
    async def scenario() -> None:
        clock = {"now": 100.0}
        bus = EventBus(dedup_window=0.5, clock=lambda: clock["now"])
        seen: list[int] = []

        async def handler(event: Event) -> None:
            seen.append(event.payload["value"])

        bus.subscribe("dup", handler)
        await bus.start()
        assert await bus.publish(Event.create("dup", value=1)) == 1
        assert await bus.publish(Event.create("dup", value=1)) == 0
        assert await bus.publish(Event.create("dup", value=2)) == 1
        clock["now"] += 0.25
        assert await bus.publish(Event.create("dup", value=1)) == 0
        clock["now"] += 0.3
        assert await bus.publish(Event.create("dup", value=1)) == 1
        await bus.flush()
        await bus.stop()
        assert seen == [1, 2, 1]

    asyncio.run(scenario())


def test_subscriber_exception_isolation() -> None:
    async def scenario() -> None:
        bus = EventBus()
        calls: list[str] = []

        async def exploding(event: Event) -> None:
            calls.append("exploding")
            raise RuntimeError("boom")

        async def healthy(event: Event) -> None:
            calls.append("healthy")

        bus.subscribe("fragile", exploding)
        bus.subscribe("fragile", healthy)
        await bus.start()
        count = await bus.publish(Event.create("fragile"))
        await bus.flush()
        assert count == 2
        assert calls == ["exploding", "healthy"]
        assert bus.running

        await bus.publish(Event.create("fragile", n=1))
        await bus.flush()
        assert calls == ["exploding", "healthy", "exploding", "healthy"]
        await bus.stop()

    asyncio.run(scenario())


def test_bounded_queue_drop_policies() -> None:
    async def oldest_scenario() -> None:
        bus = EventBus(maxsize=2, drop_policy="oldest")
        seen: list[int] = []

        async def handler(event: Event) -> None:
            seen.append(event.payload["n"])

        bus.subscribe("q", handler)
        for number in range(3):
            await bus.publish(Event.create("q", n=number))
        assert bus.pending == 2
        assert bus.dropped == 1
        await bus.start()
        await bus.flush()
        await bus.stop()
        assert seen == [1, 2]

    async def newest_scenario() -> None:
        bus = EventBus(maxsize=1, drop_policy="newest")
        seen: list[int] = []

        async def handler(event: Event) -> None:
            seen.append(event.payload["n"])

        bus.subscribe("q", handler)
        assert await bus.publish(Event.create("q", n=1)) == 1
        assert await bus.publish(Event.create("q", n=2)) == 0
        assert bus.pending == 1
        assert bus.dropped == 1
        await bus.start()
        await bus.flush()
        await bus.stop()
        assert seen == [1]

    asyncio.run(oldest_scenario())
    asyncio.run(newest_scenario())


def test_task_cancellation() -> None:
    async def scenario() -> None:
        manager = TaskManager()
        started = asyncio.Event()

        async def forever() -> None:
            started.set()
            await asyncio.Event().wait()

        task = manager.create("forever", forever())
        await started.wait()
        assert manager.tasks["forever"] is task
        assert await manager.cancel("forever") is True
        assert task.cancelled()
        assert manager.tasks == {}
        assert await manager.cancel("forever") is False

        created = [manager.create(f"task-{index}", forever()) for index in range(3)]
        await started.wait()
        await manager.cancel_all()
        assert all(task.cancelled() for task in created)
        assert manager.tasks == {}

    asyncio.run(scenario())


def test_scheduler_tick_with_fake_sleep() -> None:
    async def scenario() -> None:
        delays: list[float] = []
        ticks: list[int] = []
        gate = asyncio.Event()

        async def fake_sleep(delay: float) -> None:
            delays.append(delay)
            await gate.wait()
            gate.clear()

        scheduler = Scheduler(sleep=fake_sleep, clock=lambda: 0.0)

        async def tick() -> None:
            ticks.append(len(ticks) + 1)
            if len(ticks) >= 3:
                scheduler.stop()

        scheduler.every("tick", 0.05, tick)
        scheduler.start()

        async def wait_for(predicate: Callable[[], bool]) -> None:
            for _ in range(1000):
                if predicate():
                    return
                await asyncio.sleep(0)
            raise AssertionError("condition was not reached")

        for expected in (1, 2, 3):
            def _delays_ready(target: int = expected) -> bool:
                return len(delays) >= target

            def _ticks_ready(target: int = expected) -> bool:
                return len(ticks) >= target

            await wait_for(_delays_ready)
            gate.set()
            await wait_for(_ticks_ready)
            assert len(ticks) == expected

        await scheduler.join()
        assert delays[:3] == [0.05, 0.05, 0.05]
        assert ticks == [1, 2, 3]
        assert not scheduler.running

    asyncio.run(scenario())


def test_config_json(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        """
        {
          "runtime": {"workers": 4},
          "logging": {"level": "DEBUG"},
          "monitoring": {"enabled": true},
          "storage": {"path": "data"},
          "security": {"strict": false}
        }
        """,
        encoding="utf-8",
    )
    config = FictionConfig.load(str(path))
    assert config.get("runtime.workers") == 4
    assert config.get("logging.level") == "DEBUG"
    assert config.get("monitoring.enabled") is True
    assert config.get("storage.path") == "data"
    assert config.get("security.strict") is False
    assert config.get("storage.missing", "fallback") == "fallback"


def test_config_yaml_subset(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(
        """
        # top-level comments and 2-space nesting
        runtime:
          workers: 2
          debug: true
        logging:
          level: INFO  # trailing comment
        monitoring:
          tags: [alpha, beta]
        storage:
          backends:
            - local
            - s3
          archive:
            path: /tmp/archive
        security:
          note: "keep # this"
          ratio: 0.25
        """,
        encoding="utf-8",
    )
    config = FictionConfig.load(str(path))
    assert config.runtime == {"workers": 2, "debug": True}
    assert config.logging["level"] == "INFO"
    assert config.monitoring["tags"] == ["alpha", "beta"]
    assert config.storage["backends"] == ["local", "s3"]
    assert config.get("storage.archive.path") == "/tmp/archive"
    assert config.security["note"] == "keep # this"
    assert config.security["ratio"] == 0.25


def test_config_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(
        """
        runtime:
          workers: 2
        logging:
          level: INFO
        """,
        encoding="utf-8",
    )
    monkeypatch.setenv("FICTION_RUNTIME_WORKERS", "8")
    monkeypatch.setenv("FICTION_LOGGING_LEVEL", "DEBUG")
    monkeypatch.setenv("FICTION_RUNTIME_NESTED__FLAG", "on")
    config = FictionConfig.load(str(path))
    assert config.runtime["workers"] == 8
    assert config.logging["level"] == "DEBUG"
    assert config.runtime["nested"]["flag"] is True


def test_lifecycle_lifo_and_error_isolation() -> None:
    async def scenario() -> None:
        order: list[str] = []
        lifecycle = Lifecycle()

        async def start_one() -> None:
            order.append("start-one")

        async def broken_start() -> None:
            order.append("broken-start")
            raise RuntimeError("start failure")

        async def start_two() -> None:
            order.append("start-two")

        async def stop_one() -> None:
            order.append("stop-one")

        async def stop_two() -> None:
            order.append("stop-two")

        async def broken_stop() -> None:
            order.append("broken-stop")
            raise RuntimeError("stop failure")

        lifecycle.on_start(start_one)
        lifecycle.on_start(broken_start)
        lifecycle.on_start(start_two)
        lifecycle.on_stop(stop_one)
        lifecycle.on_stop(stop_two)
        lifecycle.on_stop(broken_stop)

        await lifecycle.start()
        assert lifecycle.started
        await lifecycle.stop()
        assert not lifecycle.started
        assert order == [
            "start-one",
            "broken-start",
            "start-two",
            "broken-stop",
            "stop-two",
            "stop-one",
        ]

        await lifecycle.stop()
        assert order == [
            "start-one",
            "broken-start",
            "start-two",
            "broken-stop",
            "stop-two",
            "stop-one",
        ]

    asyncio.run(scenario())


def test_registry() -> None:
    registry: Registry[str] = Registry()
    registry.register("alpha", "A")
    registry.register("beta", "B")
    assert registry.get("alpha") == "A"
    assert registry.all() == {"alpha": "A", "beta": "B"}
    assert "alpha" in registry

    try:
        registry.register("alpha", "duplicate")
    except ValueError:
        pass
    else:  # pragma: no cover - explicit failure path
        raise AssertionError("duplicate registration must raise")

    try:
        registry.get("missing")
    except KeyError:
        pass
    else:  # pragma: no cover - explicit failure path
        raise AssertionError("missing key must raise")


def test_runtime_start_stop_idempotency_and_no_leaked_tasks() -> None:
    async def scenario() -> None:
        runtime = Runtime({"runtime": {"event_queue_size": 16}})
        seen: list[str] = []

        async def record(event: Event) -> None:
            seen.append(event.name)

        runtime.bus.subscribe("runtime.started", record)
        runtime.bus.subscribe("runtime.stopped", record)

        assert await runtime.start() is runtime
        await runtime.start()
        await runtime.bus.flush()
        assert runtime.healthy is True

        runtime.register_task("background", asyncio.Event().wait())
        assert "background" in runtime.tasks.tasks

        await runtime.stop()
        await runtime.stop()
        assert runtime.healthy is False
        assert runtime.tasks.tasks == {}
        assert seen == ["runtime.started", "runtime.stopped"]
        assert asyncio.all_tasks() == {asyncio.current_task()}

    asyncio.run(scenario())
