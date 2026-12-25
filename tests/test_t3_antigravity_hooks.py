import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "nix/scripts/sync-t3-antigravity-hooks.py"


def sync(home: Path, *args: str) -> str:
    return subprocess.check_output([sys.executable, SCRIPT, home, *args], text=True)


def test_sync_t3_antigravity_hooks(tmp_path: Path) -> None:
    source = tmp_path / ".gemini/config/hooks.json"
    source.parent.mkdir(parents=True)
    source.write_text('{"quota-awareness": {}}\n')

    p1 = tmp_path / ".t3/userdata/providers/antigravity/hash-one/config"
    p2 = tmp_path / ".t3/userdata/providers/antigravity/hash-two/config"
    p1.mkdir(parents=True)
    p2.mkdir(parents=True)
    (tmp_path / ".t3/userdata/providers/antigravity/not-a-dir").write_text("ignore")

    dry = sync(tmp_path, "--dry-run")
    assert str(p1 / "hooks.json") in dry
    assert str(p2 / "hooks.json") in dry
    assert not (p1 / "hooks.json").exists()
    assert not (p2 / "hooks.json").exists()

    out = sync(tmp_path)
    assert str(p1 / "hooks.json") in out
    assert str(p2 / "hooks.json") in out
    for cfg in (p1, p2):
        link = cfg / "hooks.json"
        assert link.is_symlink()
        assert link.readlink() == source
        assert link.samefile(source)

    # Idempotent on subsequent runs.
    assert sync(tmp_path) == ""


def test_preserve_existing_user_files_and_custom_symlinks(tmp_path: Path) -> None:
    source = tmp_path / ".gemini/config/hooks.json"
    source.parent.mkdir(parents=True)
    source.write_text('{"quota-awareness": {}}\n')

    p_regular = tmp_path / ".t3/userdata/providers/antigravity/regular/config"
    p_custom = tmp_path / ".t3/userdata/providers/antigravity/custom/config"
    p_regular.mkdir(parents=True)
    p_custom.mkdir(parents=True)

    (p_regular / "hooks.json").write_text('{"custom": true}\n')
    custom_target = tmp_path / "custom-hooks.json"
    custom_target.write_text("{}\n")
    (p_custom / "hooks.json").symlink_to(custom_target)

    assert sync(tmp_path) == ""
    assert not (p_regular / "hooks.json").is_symlink()
    assert (p_regular / "hooks.json").read_text() == '{"custom": true}\n'
    assert (p_custom / "hooks.json").readlink() == custom_target


def test_noop_when_source_or_t3_root_missing(tmp_path: Path) -> None:
    assert sync(tmp_path) == ""

    p1 = tmp_path / ".t3/userdata/providers/antigravity/hash-one/config"
    p1.mkdir(parents=True)
    # Source missing -> no-op.
    assert sync(tmp_path) == ""
    assert not (p1 / "hooks.json").exists()
