#!/usr/bin/env python3
"""Public repository hygiene and leak-prevention checker.

Blocks corporate emails, internal hostnames/paths/trackers/tooling,
unapproved agent skills, unencrypted secret files, and corporate git commit
identities from entering this public repository.

Optional local-only private patterns (kept outside git) can be loaded from
`$DOTS_PRIVATE_LEAK_PATTERNS` or `~/.config/dots/private-leak-patterns.txt`
(one regex per line; blank lines and `#` comments are ignored).
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Explicitly approved public skill directories under dot_agents/skills/.
# Using an allowlist prevents internal skills from being added without listing
# internal skill names inside a public repository.
ALLOWED_PUBLIC_SKILLS = frozenset(
    {
        "authoring",
        "dynamic-fleet-routing",
        "ebook-pipeline",
        "grill-me",
        "gws-docs",
        "incremental-squash",
        "learn",
        "local-image-gen",
        "nm-apply-amend",
        "parallel-review-fix-swarm",
        "qtile-vnc",
        "selective-amend",
        "session-audit",
        "shipping",
        "still-needed",
    }
)

# Paths that must never be tracked unencrypted in this public repository.
FORBIDDEN_EXACT_PATHS = frozenset(
    {
        "dot_agents/cloudtop.md",
        "dot_config/notify/config.local.env",
        "dot_config/qtile/github_token",
        "dot_config/zsh/env/cloudtop.zsh",
        "dot_config/zsh/env/secrets.local.zsh",
        "dot_config/zsh/env/secrets.zsh",
    }
)

FORBIDDEN_BASENAMES = frozenset({"key.txt", "keys.txt"})

FORBIDDEN_SUFFIXES = (".local.env", ".local.zsh")

# Skip encrypted payloads and third-party lockfiles for content regex scans
# (path policy checks still apply to every path).
CONTENT_SKIP_PATHS = frozenset({"flake.lock"})
CONTENT_SKIP_SUFFIXES = (".age",)

# Only the checker and its unit tests may use inline `public-hygiene:ignore`
# markers for pattern literals and test fixtures.
INLINE_IGNORE_ALLOWED_FILES = frozenset(
    {
        "tests/check_public_hygiene.py",
        "tests/test_public_hygiene.py",
    }
)

# Narrow allowlist for the explicit global agent rule reminding agents not to
# use corporate emails in public OSS commits.
POLICY_LINE_ALLOWLIST: dict[str, re.Pattern[str]] = {
    "dot_agents/AGENTS.md.tmpl": re.compile(
        r"keep `@google\.com` emails/names out of public OSS commits"  # public-hygiene:ignore
    ),
}

PUBLIC_CONTENT_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("corp-email", re.compile(r"@google\.com\b", re.IGNORECASE)),  # public-hygiene:ignore
    ("corp-hostname", re.compile(r"\.googlers\.com\b", re.IGNORECASE)),  # public-hygiene:ignore
    ("corp-domain", re.compile(r"\bcorp\.google\.com\b", re.IGNORECASE)),  # public-hygiene:ignore
    (
        "internal-repo-path",
        re.compile(
            r"(?:/google/|/usr/local/google/|//depot/google3|\bgoogle3/)",  # public-hygiene:ignore
            re.IGNORECASE,
        ),
    ),
    (
        "internal-tracker",
        re.compile(r"(?<![/\w.-])(?:b|cl)/[0-9]{7,}\b"),
    ),  # public-hygiene:ignore
    (
        "internal-tooling",
        re.compile(
            r"\b(?:gcert|citc|stubby|buganizer|onesupport)\b",  # public-hygiene:ignore
            re.IGNORECASE,
        ),
    ),
)

COMMIT_IDENTITY_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("corp-email", re.compile(r"@google\.com\b", re.IGNORECASE)),  # public-hygiene:ignore
    ("corp-hostname", re.compile(r"\.googlers\.com\b", re.IGNORECASE)),  # public-hygiene:ignore
    ("corp-domain", re.compile(r"\bcorp\.google\.com\b", re.IGNORECASE)),  # public-hygiene:ignore
)


def load_private_patterns(path: Path | None = None) -> list[tuple[str, re.Pattern[str]]]:
    """Load optional local-only regexes from a file outside git."""
    if path is None:
        env_path = os.environ.get("DOTS_PRIVATE_LEAK_PATTERNS")
        if env_path:
            path = Path(env_path).expanduser()
        else:
            xdg = os.environ.get("XDG_CONFIG_HOME")
            base = Path(xdg) if xdg else Path.home() / ".config"
            path = base / "dots" / "private-leak-patterns.txt"
    if not path.is_file():
        return []
    rules: list[tuple[str, re.Pattern[str]]] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            rules.append((f"private-pattern:{lineno}", re.compile(line, re.IGNORECASE)))
        except re.error as exc:
            raise ValueError(f"Invalid regex in {path}:{lineno}: {exc}") from exc
    return rules


def normalize_rel_path(path: Path, repo_root: Path) -> str:
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return path.as_posix().lstrip("./")


def check_path_policy(rel_path: str) -> list[str]:
    violations: list[str] = []
    if rel_path in FORBIDDEN_EXACT_PATHS:
        violations.append(f"{rel_path}: unencrypted/local-only secret file must not be tracked")
    basename = Path(rel_path).name
    if basename in FORBIDDEN_BASENAMES:
        violations.append(f"{rel_path}: key material file '{basename}' must not be tracked")
    if rel_path.endswith(FORBIDDEN_SUFFIXES):
        violations.append(f"{rel_path}: local-only override file must not be tracked")
    if rel_path.startswith("dot_agents/skills/"):
        parts = Path(rel_path).parts
        if len(parts) >= 3:
            skill_name = parts[2]
            if skill_name not in ALLOWED_PUBLIC_SKILLS:
                violations.append(
                    f"{rel_path}: unapproved skill '{skill_name}' (add public skills to "
                    f"ALLOWED_PUBLIC_SKILLS in tests/check_public_hygiene.py)"
                )
    return violations


def check_file_content(
    rel_path: str,
    file_path: Path,
    rules: list[tuple[str, re.Pattern[str]]],
) -> list[str]:
    if rel_path in CONTENT_SKIP_PATHS or rel_path.endswith(CONTENT_SKIP_SUFFIXES):
        return []
    if not file_path.is_file() or file_path.is_symlink():
        return []
    raw = file_path.read_bytes()
    if b"\x00" in raw:
        return []
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return []

    allow_inline_ignore = rel_path in INLINE_IGNORE_ALLOWED_FILES
    policy_allow = POLICY_LINE_ALLOWLIST.get(rel_path)
    violations: list[str] = []

    for lineno, line in enumerate(text.splitlines(), start=1):
        if allow_inline_ignore and "public-hygiene:ignore" in line:
            continue
        if policy_allow is not None and policy_allow.search(line):
            continue
        for rule_name, rx in rules:
            if rx.search(line):
                violations.append(f"{rel_path}:{lineno}: matched [{rule_name}]")
    return violations


def check_current_git_ident(
    repo_root: Path,
    rules: list[tuple[str, re.Pattern[str]]],
) -> list[str]:
    """Verify configured git author/committer identity before committing."""
    violations: list[str] = []
    for var in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "var", var],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            # Headless CI runners may have no global user.email configured.
            continue
        ident = proc.stdout.strip()
        for rule_name, rx in rules:
            if rx.search(ident):
                violations.append(f"{var}: forbidden identity matched [{rule_name}]")
    return violations


def check_commit_range(
    repo_root: Path,
    commit_range: str,
    ident_rules: list[tuple[str, re.Pattern[str]]],
    msg_rules: list[tuple[str, re.Pattern[str]]],
) -> list[str]:
    """Verify author, committer, and message for every commit in a git range."""
    proc = subprocess.run(
        [
            "git",
            "-C",
            str(repo_root),
            "log",
            "--format=%H%x00%an%x00%ae%x00%cn%x00%ce%x00%B%x1e",
            commit_range,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return [f"git log failed for range '{commit_range}': {proc.stderr.strip()}"]

    violations: list[str] = []
    for record in proc.stdout.split("\x1e"):
        record = record.strip("\n")
        if not record:
            continue
        parts = record.split("\x00", 5)
        if len(parts) != 6:
            continue
        sha, author_name, author_email, committer_name, committer_email, body = parts
        short = sha[:8]
        for label, value in (
            ("author", f"{author_name} <{author_email}>"),
            ("committer", f"{committer_name} <{committer_email}>"),
        ):
            for rule_name, rx in ident_rules:
                if rx.search(value):
                    violations.append(f"commit {short} ({label}): matched [{rule_name}]")
        for rule_name, rx in msg_rules:
            if rx.search(body):
                violations.append(f"commit {short} (message): matched [{rule_name}]")
    return violations


def list_tracked_files(repo_root: Path) -> list[str]:
    out = subprocess.check_output(
        ["git", "-C", str(repo_root), "ls-files", "-z"],
        text=True,
    )
    return [entry for entry in out.split("\x00") if entry]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo",
        type=Path,
        default=REPO_ROOT,
        help="Repository root (default: repo containing this script)",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Scan every git-tracked file in the repository",
    )
    parser.add_argument(
        "--check-git-ident",
        action="store_true",
        help="Check current GIT_AUTHOR_IDENT and GIT_COMMITTER_IDENT",
    )
    parser.add_argument(
        "--check-commits",
        metavar="RANGE",
        help="Check author, committer, and message of commits in git RANGE (e.g. origin/main..HEAD)",
    )
    parser.add_argument(
        "--private-patterns",
        type=Path,
        default=None,
        help="Optional local-only file containing extra forbidden regexes",
    )
    parser.add_argument("files", nargs="*", help="Files to check (from pre-commit or CLI)")
    args = parser.parse_args(argv)

    repo_root = args.repo.resolve()
    try:
        private_rules = load_private_patterns(args.private_patterns)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    content_rules = list(PUBLIC_CONTENT_RULES) + private_rules
    ident_rules = list(COMMIT_IDENTITY_RULES) + private_rules

    rel_paths: list[str] = []
    if args.all:
        rel_paths.extend(list_tracked_files(repo_root))
    for raw in args.files:
        p = Path(raw)
        if not p.is_absolute():
            p = (Path.cwd() / p).resolve()
        rel_paths.append(normalize_rel_path(p, repo_root))

    violations: list[str] = []
    seen: set[str] = set()
    for rel in rel_paths:
        if rel in seen:
            continue
        seen.add(rel)
        violations.extend(check_path_policy(rel))
        violations.extend(check_file_content(rel, repo_root / rel, content_rules))

    if args.check_git_ident:
        violations.extend(check_current_git_ident(repo_root, ident_rules))

    if args.check_commits:
        violations.extend(
            check_commit_range(repo_root, args.check_commits, ident_rules, content_rules)
        )

    if violations:
        print("Public repository hygiene check failed:", file=sys.stderr)
        for item in violations:
            print(f"  - {item}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
