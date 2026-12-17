"""Local runner for the Phase 1 client-to-backend integration smoke suite.

Usage:
    # Against a real backend checkout/worktree:
    SENTINEL_BACKEND_DIR=/tmp/sentinel-backend-worktree python tests/integration/run_smoke.py

    # Against the built-in MOCK BACKEND fallback:
    python tests/integration/run_smoke.py
"""

from __future__ import annotations

import os
import subprocess
import sys


def main() -> int:
    backend_dir = os.getenv("SENTINEL_BACKEND_DIR", "").strip()
    if backend_dir:
        print(f"Running integration smoke against REAL BACKEND: {backend_dir}")
    else:
        print("SENTINEL_BACKEND_DIR not set; running against MOCK BACKEND.")

    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "tests/integration",
        "-m",
        "integration",
        "-q",
        "-s",
    ]
    return subprocess.call(cmd)


if __name__ == "__main__":
    raise SystemExit(main())
