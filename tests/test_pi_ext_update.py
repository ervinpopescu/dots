from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "nix/scripts/pi-ext-update.py"
spec = importlib.util.spec_from_file_location("pi_ext_update", SCRIPT)
assert spec is not None and spec.loader is not None
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def fake(kind: str, name: str) -> str:
    return "1.2.3" if kind == "npm" else "abc123"


def test_pins_unpinned_and_repins_pinned_sources():
    text = """packages = [
      "git:github.com/owner/repo"
      "git:github.com/owner/repo2@deadbeef"
      "npm:@scope/pkg"
      "npm:plain@0.1.0"
    ];
    other = "npm:"; note = "npm:not a source";"""
    out = mod.pin(text, fake)
    assert '"git:github.com/owner/repo@abc123"' in out
    assert '"git:github.com/owner/repo2@abc123"' in out
    assert '"npm:@scope/pkg@1.2.3"' in out
    assert '"npm:plain@1.2.3"' in out
    assert '"npm:"' in out and '"npm:not a source"' in out


def test_repo_sources_are_all_pinned_and_in_sync():
    sources = [list(mod.SOURCE_RE.finditer(path.read_text())) for path in mod.FILES]
    for path, matches in zip(mod.FILES, sources):
        unpinned = [m[0] for m in matches if not m["ref"]]
        assert matches and not unpinned, f"{path.name} has unpinned sources: {unpinned}"
    assert {m[0] for m in sources[0]} == {m[0] for m in sources[1]}
