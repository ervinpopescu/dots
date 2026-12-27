#!/usr/bin/env python3
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from cptn_fleet.monitor import main

if __name__ == "__main__":
    raise SystemExit(main())
