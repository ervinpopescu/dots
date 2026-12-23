#!/usr/bin/env python3
"""Pin every Pi package source in dots to its latest npm version or git commit.

Rewrites the Home Manager list and the transitional chezmoi template together
so the chezmoi-parity check keeps matching. Review the result with git diff.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
FILES = (
    REPO_ROOT / "nix/home/profiles/agents.nix",
    REPO_ROOT / "dot_pi/private_agent/settings.json.tmpl",
)
# "npm:<name>[@version]" or "git:<host>/<owner>/<repo>[@ref]" as a quoted string.
SOURCE_RE = re.compile(
    r'"(npm|git):((?:@[\w.-]+/)?[\w.-]+(?:/[\w.-]+/[\w.-]+)?)(?:@(?P<ref>[\w.^~+-]+))?"'
)


def latest(kind: str, name: str) -> str:
    if kind == "npm":
        cmd = ["npm", "view", name, "version"]
    else:
        cmd = ["git", "ls-remote", f"https://{name}", "HEAD"]
    out = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.split()
    if not out:
        raise RuntimeError(f"no version found for {kind}:{name}")
    return out[0]


def pin(text: str, resolve) -> str:
    return SOURCE_RE.sub(lambda m: f'"{m[1]}:{m[2]}@{resolve(m[1], m[2])}"', text)


def main() -> int:
    cache: dict[tuple[str, str], str] = {}

    def resolve(kind: str, name: str) -> str:
        if (kind, name) not in cache:
            cache[(kind, name)] = latest(kind, name)
        return cache[(kind, name)]

    for path in FILES:
        path.write_text(pin(path.read_text(), resolve))
    for (kind, name), version in sorted(cache.items()):
        print(f"{kind}:{name}@{version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
