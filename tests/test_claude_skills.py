import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "nix/scripts/sync-claude-skills.py"


def sync(home: Path, *args: str) -> str:
    return subprocess.check_output([sys.executable, SCRIPT, home, *args], text=True)


def skill(path: Path) -> None:
    path.mkdir(parents=True)
    (path / "SKILL.md").write_text(path.name)


def test_sync_claude_skills(tmp_path: Path) -> None:
    shared = tmp_path / ".agents/skills"
    claude = tmp_path / ".claude/skills"
    skill(tmp_path / "store/managed")
    shared.mkdir(parents=True)
    (shared / "managed").symlink_to(tmp_path / "store/managed")
    skill(shared / "local")
    (shared / "incomplete").mkdir()
    for name in ("synced", "Anthropic-Skills", ".hidden", "excluded"):
        skill(shared / name)

    assert "local" in sync(tmp_path, "--dry-run", "--exclude", "excluded")
    assert not claude.exists()
    sync(tmp_path, "--exclude", "excluded")
    assert {p.name for p in claude.iterdir()} == {"managed", "local"}
    for name in ("managed", "local"):
        assert (claude / name).readlink() == Path("../../.agents/skills") / name
        assert (claude / name / "SKILL.md").samefile(shared / name / "SKILL.md")
    assert not sync(tmp_path, "--exclude", "excluded")

    (shared / "managed").unlink()
    assert "managed" in sync(tmp_path, "--dry-run", "--exclude", "local")
    assert (claude / "managed").is_symlink()
    sync(tmp_path, "--exclude", "local")
    assert not (claude / "managed").is_symlink()
    assert not (claude / "local").is_symlink()
    assert (shared / "local/SKILL.md").is_file()


def test_preserve_claude_entries(tmp_path: Path) -> None:
    shared = tmp_path / ".agents/skills"
    claude = tmp_path / ".claude/skills"
    for name in ("custom", "foreign", "synced", "file"):
        skill(shared / name)
    skill(claude / "custom")
    (claude / "custom/SKILL.md").write_text("override")
    skill(claude / "synced/account")
    (claude / "foreign").symlink_to("missing")
    (claude / "file").write_text("keep")
    sync(tmp_path)
    assert (claude / "custom/SKILL.md").read_text() == "override"
    assert (claude / "synced/account/SKILL.md").read_text() == "account"
    assert (claude / "foreign").readlink() == Path("missing")
    assert (claude / "file").read_text() == "keep"


def test_leave_symlinked_claude_root_untouched(tmp_path: Path) -> None:
    skill(tmp_path / ".agents/skills/local")
    claude = tmp_path / ".claude/skills"
    claude.parent.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    claude.symlink_to(external)
    sync(tmp_path)
    assert not list(external.iterdir())


def test_existing_alias_avoids_shadowing_builtin(tmp_path: Path) -> None:
    shared = tmp_path / ".agents/skills"
    claude = tmp_path / ".claude/skills"
    skill(shared / "review")
    claude.mkdir(parents=True)
    alias = claude / "shared-review"
    alias.symlink_to("../../.agents/skills/review")
    assert not sync(tmp_path)
    assert not (claude / "review").exists()
    assert alias.samefile(shared / "review")
