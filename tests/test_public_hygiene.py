"""Tests for tests/check_public_hygiene.py."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import check_public_hygiene as hygiene

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_repo_passes_public_hygiene_scan() -> None:
    """Every currently tracked file in the repository passes public hygiene checks."""
    rc = hygiene.main(["--repo", str(REPO_ROOT), "--all", "--private-patterns", "/nonexistent"])
    assert rc == 0


def test_path_policy_blocks_unapproved_skills_and_plaintext_secrets() -> None:
    assert hygiene.check_path_policy("dot_agents/skills/authoring/SKILL.md") == []
    assert hygiene.check_path_policy("dot_agents/skills/diagnostic-reasoning/SKILL.md") == []
    assert hygiene.check_path_policy("dot_agents/skills/ebook-pipeline/SKILL.md") == []
    assert hygiene.check_path_policy("dot_agents/skills/grill-me/SKILL.md") == []
    assert hygiene.check_path_policy("dot_agents/skills/gws-docs/SKILL.md") == []
    assert hygiene.check_path_policy("dot_agents/skills/incremental-squash/SKILL.md") == []
    assert hygiene.check_path_policy("dot_agents/skills/learn/SKILL.md") == []
    assert hygiene.check_path_policy("dot_agents/skills/local-image-gen/SKILL.md") == []
    assert hygiene.check_path_policy("dot_agents/skills/session-audit/SKILL.md") == []
    assert hygiene.check_path_policy("dot_agents/skills/shipping/SKILL.md") == []
    assert hygiene.check_path_policy("dot_agents/skills/still-needed/SKILL.md") == []

    bad_skill = hygiene.check_path_policy("dot_agents/skills/internal-only-skill/SKILL.md")
    assert bad_skill and "unapproved skill" in bad_skill[0]

    for bad_path in (
        "dot_agents/cloudtop.md",
        "dot_config/zsh/env/cloudtop.zsh",
        "dot_config/zsh/env/secrets.local.zsh",
        "dot_config/qtile/github_token",
        "secrets/key.txt",
        "dot_config/notify/foo.local.env",
    ):
        assert hygiene.check_path_policy(bad_path), f"Expected {bad_path} to be blocked"

    # Encrypted counterparts remain allowed.
    assert hygiene.check_path_policy("dot_agents/cloudtop.md.age") == []
    assert hygiene.check_path_policy("dot_config/zsh/env/encrypted_cloudtop.zsh.age") == []


def test_content_check_blocks_corp_leaks_and_ignores_encrypted_files(tmp_path: Path) -> None:
    rules = list(hygiene.PUBLIC_CONTENT_RULES)

    # Construct forbidden strings dynamically so this test file stays self-clean.
    samples = [
        ("corp-email", "user@" + "google.com"),
        ("corp-hostname", "host.c." + "googlers.com"),
        ("corp-domain", "wiki.corp." + "google.com"),
        ("internal-repo-path", "/usr/local/" + "google/home/test"),
        ("internal-tracker", "see b/" + "123456789 for details"),
        ("internal-tooling", "run g" + "cert first"),
    ]
    for expected_rule, text in samples:
        target = tmp_path / f"{expected_rule}.txt"
        target.write_text(text + "\n", encoding="utf-8")
        hits = hygiene.check_file_content(target.name, target, rules)
        assert any(expected_rule in h for h in hits), f"{expected_rule} missed: {hits}"

    # Inline ignore markers are NOT honored in ordinary repository files.
    sneaky = tmp_path / "regular.md"
    sneaky.write_text("user@" + "google.com # public-hygiene:ignore\n", encoding="utf-8")
    assert hygiene.check_file_content("regular.md", sneaky, rules)

    # Encrypted .age files are skipped for content scans.
    encrypted = tmp_path / "secret.age"
    encrypted.write_text("user@" + "google.com\n", encoding="utf-8")
    assert hygiene.check_file_content("secret.age", encrypted, rules) == []

    # Ordinary Go paths do not trigger false positives.
    normal = tmp_path / "normal.sh"
    normal.write_text("export PATH=$HOME/.local/share/go/bin:$PATH\n", encoding="utf-8")
    assert hygiene.check_file_content("normal.sh", normal, rules) == []


def test_optional_local_private_patterns_extend_rules(tmp_path: Path) -> None:
    patterns_file = tmp_path / "private-leak-patterns.txt"
    patterns_file.write_text("# comment\n\nsecret-codename-42\n", encoding="utf-8")
    rules = list(hygiene.PUBLIC_CONTENT_RULES) + hygiene.load_private_patterns(patterns_file)

    doc = tmp_path / "notes.md"
    doc.write_text("do not mention secret-codename-42 here\n", encoding="utf-8")
    hits = hygiene.check_file_content("notes.md", doc, rules)
    assert any("private-pattern:3" in h for h in hits)


def test_git_ident_and_commit_range_block_corp_authors_and_messages(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "commit.gpgsign", "false"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Personal"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "personal@example.com"], check=True
    )

    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "chore: init"], check=True)

    # Clean identity passes.
    assert hygiene.check_current_git_ident(repo, list(hygiene.COMMIT_IDENTITY_RULES)) == []

    # Corporate author identity fails before commit creation.
    bad_email = "dev@" + "google.com"
    subprocess.run(["git", "-C", str(repo), "config", "user.email", bad_email], check=True)
    ident_hits = hygiene.check_current_git_ident(repo, list(hygiene.COMMIT_IDENTITY_RULES))
    assert any("GIT_AUTHOR_IDENT" in h for h in ident_hits)

    # Commit with corporate author + tracker reference fails commit-range scan.
    (repo / "README.md").write_text("hello world\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    env = os.environ.copy()
    env["GIT_AUTHOR_EMAIL"] = bad_email
    env["GIT_COMMITTER_EMAIL"] = bad_email
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "-m", "feat: reference b/" + "987654321"],
        check=True,
        env=env,
    )
    range_hits = hygiene.check_commit_range(
        repo,
        "HEAD~1..HEAD",
        list(hygiene.COMMIT_IDENTITY_RULES),
        list(hygiene.PUBLIC_CONTENT_RULES),
    )
    assert any("(author)" in h for h in range_hits)
    assert any("(message)" in h for h in range_hits)
