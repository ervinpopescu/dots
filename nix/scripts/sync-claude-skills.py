#!/usr/bin/env python3
"""Expose shared skills to Claude without taking over Claude's own folders."""

import argparse
import os
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("home", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--exclude", action="append", default=[])
    args = parser.parse_args()

    shared = args.home / ".agents/skills"
    claude = args.home / ".claude/skills"
    if not shared.is_dir() or claude.is_symlink():
        return

    # Inspect the live directory after Home Manager has installed its links.
    # This includes local skills that aren't part of the flake.
    names = {path.name for path in shared.iterdir()}
    links = [p for p in claude.iterdir() if p.is_symlink()] if claude.is_dir() else []
    names.update(link.name for link in links)
    # A user can alias a skill to avoid shadowing a built-in Claude command.
    linked = {os.path.abspath(claude / link.readlink()) for link in links}

    for name in sorted(names):
        if name.startswith(".") or name.lower() in {"synced", "anthropic-skills"}:
            continue
        link = claude / name
        target = f"../../.agents/skills/{name}"
        wanted = name not in args.exclude and (shared / name / "SKILL.md").is_file()
        if link.is_symlink():
            # Only prune our exact same-name links. Preserve other links, even broken ones.
            if not wanted and os.readlink(link) == target:
                print(f"Unlink {link}")
                if not args.dry_run:
                    link.unlink()
        elif wanted and not link.exists() and os.path.abspath(shared / name) not in linked:
            print(f"Link {link} -> {target}")
            if not args.dry_run:
                claude.mkdir(parents=True, exist_ok=True)
                link.symlink_to(target)


if __name__ == "__main__":
    main()
