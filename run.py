#!/usr/bin/env python3
"""Run the benchmark directly from the repository root."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from llm_coding_bench.cli import main


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
