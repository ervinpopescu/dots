#!/usr/bin/env python3
"""Symlink managed Antigravity hooks.json into T3 Code isolated provider configs."""

import argparse
import os
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("home", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    source = args.home / ".gemini/config/hooks.json"
    providers_root = args.home / ".t3/userdata/providers/antigravity"
    if not os.path.lexists(source) or not providers_root.is_dir() or providers_root.is_symlink():
        return

    target = str(source)
    for entry in sorted(providers_root.iterdir()):
        if entry.is_symlink() or not entry.is_dir():
            continue
        config_dir = entry / "config"
        if config_dir.is_symlink() or not config_dir.is_dir():
            continue
        link = config_dir / "hooks.json"
        if link.is_symlink():
            if os.readlink(link) == target:
                continue
            # Preserve custom user symlinks pointing elsewhere.
            continue
        if os.path.lexists(link):
            # Never clobber a non-symlink user file.
            continue
        print(f"Link {link} -> {target}")
        if not args.dry_run:
            link.symlink_to(target)


if __name__ == "__main__":
    main()
