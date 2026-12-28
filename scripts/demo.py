#!/usr/bin/env python3
"""Run the kill-the-primary demo. Works from a fresh clone, no install needed."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from self_healing_llm_gateway.demo import run_demo

if __name__ == "__main__":
    run_demo()
