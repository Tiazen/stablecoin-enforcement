#!/usr/bin/env python3
"""Run publication regression tests, then verify generated manuscript assets."""
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


def main():
    tests = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
    result = unittest.TextTestRunner(verbosity=2).run(tests)
    if not result.wasSuccessful():
        return 1
    return subprocess.call([sys.executable, str(ROOT / "scripts/make_paper_assets.py"), "--check"], cwd=ROOT)


if __name__ == "__main__":
    sys.exit(main())
