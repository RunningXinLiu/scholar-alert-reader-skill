#!/usr/bin/env python3
"""Checkout wrapper for the research-brief CLI."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scholar_alert_reader.research_brief import main


if __name__ == "__main__":
    main()
