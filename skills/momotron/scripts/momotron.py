#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["pydantic>=2,<3"]  # required by the native PIM binding
# ///
"""momotron entry script — run with `uv run <skill>/scripts/momotron.py`."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from momotron_lib.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
