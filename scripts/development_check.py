#!/usr/bin/env python3
"""Run the project's development checks with one command.

Exits non-zero if any check fails. Uses only the standard library to launch the
tools, so it works before any optional dependency is installed.
"""

from __future__ import annotations

import compileall
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(name: str, command: list[str]) -> bool:
    print(f"\n== {name} ==")
    print("$ " + " ".join(command))
    try:
        result = subprocess.run(command, cwd=ROOT, check=False)
    except FileNotFoundError:
        print(f"skipped: {command[0]} not found")
        return True
    if result.returncode != 0:
        print(f"FAILED: {name} (exit {result.returncode})")
        return False
    print(f"ok: {name}")
    return True


def main() -> int:
    ok = True

    print("\n== syntax ==")
    compiled = compileall.compile_dir(str(ROOT / "src"), quiet=1)
    print("ok: syntax" if compiled else "FAILED: syntax")
    ok = ok and compiled

    ok = run("tests", [sys.executable, "-m", "pytest", "-q"]) and ok
    if shutil.which("ruff") or shutil.which(sys.executable):
        ok = run("ruff", [sys.executable, "-m", "ruff", "check", "src", "tests"]) and ok
    if shutil.which("mypy"):
        ok = run("mypy", [sys.executable, "-m", "mypy", "src"]) and ok

    print("\nresult:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
