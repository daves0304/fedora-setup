#!/usr/bin/env python3
"""Run the mandatory build policy gate before the automated test suite."""
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def main():
    commands = [
        [sys.executable, "-B", str(ROOT / "scripts/check_build_policy.py")],
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-v"],
    ]
    for command in commands:
        code = subprocess.run(command, cwd=ROOT, check=False).returncode
        if code:
            return code
    return 0


if __name__ == "__main__":
    sys.exit(main())
