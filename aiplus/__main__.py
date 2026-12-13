"""Cho phép chạy `python -m aiplus`."""

import sys

from aiplus.cli import main

if __name__ == "__main__":
    sys.exit(main())
