#!/usr/bin/env python3
"""Small, honest performance benchmark for the Fiction core.

Measures cold import, runtime lifecycle, event throughput and RSS. Prints JSON so
results can be compared across runs. No third-party dependencies.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def rss_kb() -> int | None:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except OSError:
        return None
    return None


def cold_import_ms() -> float:
    code = "import time; t=time.perf_counter(); import fiction; print((time.perf_counter()-t)*1000)"
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
    )
    try:
        return round(float(result.stdout.strip()), 3)
    except ValueError:
        return -1.0


async def lifecycle_and_events() -> dict[str, float]:
    sys.path.insert(0, str(ROOT / "src"))
    from fiction.core.events import Event

    from fiction.core.runtime import Runtime

    runtime = Runtime()
    start = time.perf_counter()
    await runtime.start()
    startup_ms = (time.perf_counter() - start) * 1000

    received = 0

    async def handler(event: Event) -> None:
        nonlocal received
        received += 1

    runtime.bus.subscribe("bench.event", handler)
    count = 2000
    start = time.perf_counter()
    for index in range(count):
        await runtime.bus.publish(
            Event(name="bench.event", payload={"index": index}, source="benchmark")
        )
    elapsed = time.perf_counter() - start
    await asyncio.sleep(0)
    await runtime.stop()
    return {
        "startup_ms": round(startup_ms, 3),
        "shutdown_and_publish_ms": round(elapsed * 1000, 3),
        "events_published": count,
        "events_received": received,
        "events_per_second": round(count / elapsed) if elapsed else -1,
    }


def main() -> int:
    asyncio.set_event_loop_policy(asyncio.DefaultEventLoopPolicy())
    report = {
        "python": sys.version.split()[0],
        "cold_import_ms": cold_import_ms(),
        "rss_kb": rss_kb(),
        "loop": asyncio.run(lifecycle_and_events()),
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
