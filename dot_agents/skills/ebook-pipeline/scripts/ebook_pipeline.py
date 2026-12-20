#!/usr/bin/env python3
"""Compatibility entry point; the implementation lives in ../ebook_pipeline/."""

import importlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if __name__ == "__main__":
    raise SystemExit(importlib.import_module("ebook_pipeline.cli").main())
