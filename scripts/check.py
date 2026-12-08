"""Unified offline verification runner: lints, typed contracts, and all unit/self tests.

Usage:
    uv run --no-sync python scripts/check.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    steps: list[tuple[str, list[str]]] = []
    ruff = shutil.which("ruff")
    if ruff:
        steps.append(("ruff", [ruff, "check", "src/", "tests/", "scripts/check.py"]))
    steps.extend([
        ("hub.selftest", [sys.executable, "-m", "despatch.hub.selftest"]),
        ("analysis.selftest", [sys.executable, "-m", "despatch.analysis.selftest"]),
        ("graph.selftest", [sys.executable, "-m", "despatch.graph.selftest"]),
        (
            "despatch unit tests",
            [sys.executable, "-m", "unittest", "discover", "-s", "src/despatch", "-t", "src"],
        ),
        ("repository unit tests", [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "tests"]),
        ("web i18n", ["node", "web/test_i18n.mjs"]),
        ("web desk", ["node", "web/test_desk.mjs"]),
    ])
    for name, cmd in steps:
        print(f"=== {name} ===", flush=True)
        res = subprocess.run(cmd, cwd=ROOT)
        if res.returncode != 0:
            print(f"FAILED: {name} (exit {res.returncode})", file=sys.stderr)
            return res.returncode
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
