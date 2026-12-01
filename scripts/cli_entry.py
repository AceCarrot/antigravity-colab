#!/usr/bin/env python3
"""Unified CLI entry point (`h3-colab`) wrapping runner.py and dashboard.py."""

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "dashboard":
        sys.argv = [sys.argv[0], *sys.argv[2:]]
        from scripts import dashboard
        dashboard.main()
        return

    from scripts import runner
    runner.main()


if __name__ == "__main__":
    main()
