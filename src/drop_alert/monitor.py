"""Real host and container measurements without a monitoring server."""

from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass

from .ports import ContainerManager
from .store import Store


@dataclass
class HostMetrics:
    cpu_percent: float
    ram_used_mb: int
    ram_total_mb: int
    disk_used_gb: float
    disk_total_gb: float
    load_1: float

    @property
    def ram_percent(self) -> float:
        return (self.ram_used_mb / self.ram_total_mb * 100.0) if self.ram_total_mb else 0.0

    @property
    def disk_percent(self) -> float:
        return (self.disk_used_gb / self.disk_total_gb * 100.0) if self.disk_total_gb else 0.0


def _cpu_times() -> tuple:
    with open("/proc/stat", encoding="ascii") as handle:
        fields = handle.readline().split()[1:]
    values = [int(value) for value in fields]
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return idle, sum(values)


def host_metrics(data_dir: str = "/") -> HostMetrics:
    idle_a, total_a = _cpu_times()
    time.sleep(0.15)
    idle_b, total_b = _cpu_times()
    total_delta = total_b - total_a
    cpu = 0.0 if total_delta <= 0 else 100.0 * (1.0 - (idle_b - idle_a) / total_delta)
    mem_total = 0
    mem_available = 0
    with open("/proc/meminfo", encoding="ascii") as handle:
        for line in handle:
            if line.startswith("MemTotal:"):
                mem_total = int(line.split()[1]) // 1024
            elif line.startswith("MemAvailable:"):
                mem_available = int(line.split()[1]) // 1024
    disk_target = data_dir
    while disk_target and not os.path.exists(disk_target):
        parent = os.path.dirname(disk_target)
        if parent == disk_target:
            disk_target = "/"
            break
        disk_target = parent
    usage = shutil.disk_usage(disk_target or "/")
    return HostMetrics(
        cpu_percent=round(cpu, 1),
        ram_used_mb=max(0, mem_total - mem_available),
        ram_total_mb=mem_total,
        disk_used_gb=round(usage.used / 1_000_000_000, 1),
        disk_total_gb=round(usage.total / 1_000_000_000, 1),
        load_1=round(os.getloadavg()[0], 2),
    )


class ResourceMonitor:
    def __init__(
        self,
        store: Store,
        containers: ContainerManager | None = None,
        data_dir: str = "/var/lib/drop-alert",
        thresholds: dict[str, float] | None = None,
    ) -> None:
        self.store = store
        self.containers = containers
        self.data_dir = data_dir
        self.thresholds = thresholds or {"cpu": 85.0, "ram": 85.0, "disk": 85.0}

    def snapshot(self) -> dict[str, object]:
        metrics = host_metrics(self.data_dir)
        containers = {}
        for app in self.store.app_states():
            if self.containers is not None:
                containers[app["app_id"]] = self.containers.stats(app["app_id"])  # type: ignore[attr-defined]
        return {
            "cpu_percent": metrics.cpu_percent,
            "ram_used_mb": metrics.ram_used_mb,
            "ram_total_mb": metrics.ram_total_mb,
            "ram_percent": round(metrics.ram_percent, 1),
            "disk_used_gb": metrics.disk_used_gb,
            "disk_total_gb": metrics.disk_total_gb,
            "disk_percent": round(metrics.disk_percent, 1),
            "load_1": metrics.load_1,
            "containers": containers,
            "timestamp": time.time(),
        }

    def warnings(self, snapshot: dict[str, object] | None = None) -> list:
        data = snapshot or self.snapshot()
        warnings = []
        cpu = float(data["cpu_percent"])  # type: ignore[arg-type]
        if cpu >= self.thresholds["cpu"]:
            warnings.append(f"CPU is at {cpu}%")
        ram = float(data["ram_percent"])  # type: ignore[arg-type]
        if ram >= self.thresholds["ram"]:
            warnings.append(f"RAM is at {ram}%")
        disk = float(data["disk_percent"])  # type: ignore[arg-type]
        if disk >= self.thresholds["disk"]:
            warnings.append(f"Disk is at {disk}%")
        return warnings
