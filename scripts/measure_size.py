#!/usr/bin/env python3
"""Report footprint: source size, dependency count and imported modules."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parents[1]


def tree_size(path: Path) -> tuple[int, int]:
    files = 0
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            files += 1
            total += item.stat().st_size
    return files, total


def main() -> int:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    dependencies = project.get("project", {}).get("dependencies", [])
    optional = project.get("project", {}).get("optional-dependencies", {})

    src_files, src_bytes = tree_size(ROOT / "src")
    test_files, test_bytes = tree_size(ROOT / "tests")

    code = (
        "import sys; before=set(sys.modules); import fiction; "
        "print(len(set(sys.modules)-before)); "
        "print(','.join(sorted(m for m in set(sys.modules)-before if 'fiction' in m)))"
    )
    import subprocess

    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"},
        check=False,
    )
    lines = result.stdout.strip().splitlines()
    imported = int(lines[0]) if lines and lines[0].isdigit() else -1
    fiction_modules = lines[1].split(",") if len(lines) > 1 and lines[1] else []

    print(
        json.dumps(
            {
                "source": {"files": src_files, "bytes": src_bytes},
                "tests": {"files": test_files, "bytes": test_bytes},
                "runtime_dependencies": len(dependencies),
                "optional_groups": sorted(optional),
                "modules_imported_by_fiction": imported,
                "fiction_modules_imported": fiction_modules,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
