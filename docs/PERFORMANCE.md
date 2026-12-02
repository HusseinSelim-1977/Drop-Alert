# Performance

Fiction optimises for install size, memory, idle CPU, startup time, network
traffic, dependency count, background processes, storage writes, screenshot
frequency, and logging overhead.

## Design choices that keep it small

- **Zero required third-party dependencies.** The core uses `asyncio`,
  `sqlite3`, `pathlib`, `dataclasses`, `logging`, `subprocess`, `json`.
- **No AI in the routine path.** No model loads at startup; no download ever.
- **Bounded event queue** with duplicate suppression, so a noisy source cannot
  grow memory without limit.
- **Adaptive polling** with exponential backoff; idle sessions cost little.
- **No continuous screenshots.** Capture is explicit and capability-gated.
- **WAL SQLite** with batched-friendly repositories; no external database.
- **Optional plugins load on demand.** A missing plugin never blocks startup.

## Measuring

```bash
python scripts/benchmark.py        # startup, event throughput, memory snapshot
python scripts/measure_size.py     # source size, dependency count, import cost
```

`measure_size.py` reports the installed distribution size, the number of
third-party runtime dependencies (expected: 0), and the modules imported by
`import fiction`. `benchmark.py` measures cold import, runtime start/stop, and
event publish throughput, and reads RSS from `/proc/self/status`.

## Budgets (targets, not yet certified on every machine)

| Metric | Target |
| --- | --- |
| Core install | < 1 MB |
| Runtime dependencies | 0 |
| Idle CPU | < 1% |
| Idle RSS | < 60 MB |
| Cold start (CLI) | < 300 ms |
| Event dispatch | > 5,000 events/s |

Numbers are only reported when measured. Do not trust a claim that has no
corresponding command output.
