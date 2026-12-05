#!/usr/bin/env python3
"""Stamp or clear [HUMAN REVIEW] markers on a PR and its local git branch.

Supports GitHub (`gh`). The tool updates the PR title and body on GitHub
and records the review gate reason in local git branch configuration
(`branch.<name>.description`).

Repository playbooks (SHIPPING.md) that need a specific PR CLI binary or
global CLI flags pass them with `--cli` and `--cli-arg=<flag>`.

Uses `--body-file` with a temporary file so long PR bodies never hit
OS argument length limits.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

PREFIX = "[HUMAN REVIEW]"
SECTION_HEADER = "## Human Review Required"


def _find_cli(cli: str | None = None) -> str:
    if cli:
        resolved = shutil.which(cli)
        if not resolved:
            raise RuntimeError(f"PR CLI {cli!r} not found or not executable")
        return resolved

    found = shutil.which("gh")
    if found:
        return found
    raise RuntimeError("GitHub CLI (gh) not found on PATH")


def _base_cmd(cli: str, args: argparse.Namespace) -> list[str]:
    cmd = [cli]
    cmd.extend(args.cli_arg)
    return cmd


def _view_pr(cli: str, repo: str, args: argparse.Namespace) -> tuple[str, str]:
    cmd = _base_cmd(cli, args) + ["pr", "view", str(args.pr), "--json", "title,body"]
    data = json.loads(subprocess.check_output(cmd, cwd=repo, text=True))
    return data.get("title", ""), data.get("body", "")


def _update_pr(
    cli: str,
    repo: str,
    args: argparse.Namespace,
    title: str,
    body: str,
    add_label: bool,
) -> None:
    pr = str(args.pr)
    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".md",
        prefix=f"pr-{pr}-body-",
        encoding="utf-8",
        delete=False,
    ) as tmp:
        tmp.write(body)
        body_path = tmp.name

    try:
        cmd = _base_cmd(cli, args)
        cmd.extend(["pr", "edit", pr, "--title", title, "--body-file", body_path])
        if add_label:
            cmd.extend(["--add-label", "human-review"])
        subprocess.run(cmd, cwd=repo, check=True)
    finally:
        if os.path.exists(body_path):
            os.unlink(body_path)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Stamp or clear [HUMAN REVIEW] markers on a PR and git branch."
    )
    parser.add_argument("--repo", default=".", help="Path to git repository")
    parser.add_argument("--pr", required=True, help="Pull request number")
    parser.add_argument("--branch", required=True, help="Head branch name")
    parser.add_argument(
        "--reason",
        default="Triggered Human-Review Merge Gate.",
        help="Human-readable reason for human review",
    )
    parser.add_argument(
        "--cli",
        default=None,
        help="PR CLI executable to use instead of auto-discovery (defaults to gh)",
    )
    parser.add_argument(
        "--cli-arg",
        action="append",
        default=[],
        metavar="ARG",
        help=(
            "Global argument passed to the PR CLI before its `pr` subcommand "
            "(repeatable; e.g. --cli-arg=--repo=OWNER/REPO)"
        ),
    )
    parser.add_argument(
        "--clear",
        action="store_true",
        help="Remove [HUMAN REVIEW] title prefix and branch description",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        return _run(args)
    except RuntimeError as err:
        print(f"stamp_human_review: {err}", file=sys.stderr)
        return 2


def _run(args: argparse.Namespace) -> int:
    repo = os.path.abspath(args.repo)
    cli = _find_cli(args.cli)
    title, body = _view_pr(cli, repo, args)

    if args.clear:
        new_title = title[len(PREFIX) :].lstrip() if title.startswith(PREFIX) else title
        if new_title != title:
            _update_pr(cli, repo, args, new_title, body, add_label=False)
        subprocess.run(
            [
                "git",
                "-C",
                repo,
                "config",
                "--unset",
                f"branch.{args.branch}.description",
            ],
            check=False,
        )
        print(f"Cleared [HUMAN REVIEW] on PR #{args.pr}: {new_title}")
        return 0

    new_title = title if title.startswith(PREFIX) else f"{PREFIX} {title}"
    section = (
        f"\n\n{SECTION_HEADER}\n\n"
        f"- **Trigger:** {args.reason}\n"
        "- **Approval:** Comment `/approve` or `APPROVED_MERGE` on this PR after "
        "the `HEAD` commit timestamp (or approve via PR review) so `/ship-swarm` "
        "can merge.\n"
    )
    new_body = body if SECTION_HEADER in body else body.rstrip() + section

    _update_pr(cli, repo, args, new_title, new_body, add_label=True)
    subprocess.run(
        [
            "git",
            "-C",
            repo,
            "config",
            f"branch.{args.branch}.description",
            f"HUMAN_REVIEW: {args.reason}",
        ],
        check=True,
    )
    print(f"Stamped PR #{args.pr}: {new_title}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
