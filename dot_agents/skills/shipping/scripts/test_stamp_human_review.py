"""Tests for stamp_human_review.py. Run: python3 -m unittest -v

Each test runs the script against a throwaway git repo. A fake `gh` executable
first on PATH serves a canned PR title/body on `pr view` and logs every
invocation (plus the `--body-file` contents) as JSON lines.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
SCRIPT = os.path.join(HERE, "stamp_human_review.py")

FAKE_CLI = """#!/usr/bin/env python3
import json, os, sys

args = sys.argv[1:]
entry = {"cli": os.path.basename(sys.argv[0]), "args": args}
if "--body-file" in args:
    with open(args[args.index("--body-file") + 1], encoding="utf-8") as f:
        entry["body"] = f.read()
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(entry) + "\\n")
if "view" in args:
    print(json.dumps({
        "title": os.environ.get("FAKE_TITLE", ""),
        "body": os.environ.get("FAKE_BODY", ""),
    }))
"""

GH_URL = "https://github.com/owner/repo.git"


class StampHumanReviewTest(unittest.TestCase):
    def setUp(self):
        tmp_root = os.path.join(REPO_ROOT, "tmp")
        os.makedirs(tmp_root, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(dir=tmp_root)
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        self.bin = os.path.join(self.tmp, "bin")
        os.mkdir(self.bin)
        self.repo = os.path.join(self.tmp, "repo")
        self.log = os.path.join(self.tmp, "calls.jsonl")
        subprocess.run(["git", "init", "-q", self.repo], check=True, capture_output=True)
        self.set_origin(GH_URL)

    def tearDown(self):
        self._tmp.cleanup()

    def install(self, *names):
        for name in names:
            path = os.path.join(self.bin, name)
            with open(path, "w", encoding="utf-8") as f:
                f.write(FAKE_CLI)
            os.chmod(path, 0o755)

    def set_origin(self, url):
        subprocess.run(["git", "-C", self.repo, "remote", "add", "origin", url], check=True)

    def run_script(self, *args, title="Fix thing", body="Body text."):
        for name, target in (
            ("git", shutil.which("git")),
            ("python3", sys.executable),
        ):
            link = os.path.join(self.bin, name)
            if not os.path.lexists(link):
                os.symlink(target, link)
        env = {
            "PATH": self.bin,
            "HOME": self.tmp,
            "FAKE_LOG": self.log,
            "FAKE_TITLE": title,
            "FAKE_BODY": body,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        return subprocess.run(
            [sys.executable, SCRIPT, "--repo", self.repo, "--pr", "7", *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def branch_description(self, branch):
        return subprocess.run(
            ["git", "-C", self.repo, "config", f"branch.{branch}.description"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()

    def test_gh_stamps_pr_and_branch_description(self):
        self.install("gh")
        res = self.run_script("--branch", "feat/x", "--reason", "infra change")
        self.assertEqual(res.returncode, 0, res.stderr)

        view, update = self.calls()
        self.assertEqual(view["cli"], "gh")
        self.assertEqual(view["args"], ["pr", "view", "7", "--json", "title,body"])

        self.assertEqual(update["cli"], "gh")
        self.assertIn("pr", update["args"])
        self.assertIn("edit", update["args"])
        self.assertIn("7", update["args"])
        self.assertIn("--title", update["args"])
        self.assertEqual(
            update["args"][update["args"].index("--title") + 1],
            "[HUMAN REVIEW] Fix thing",
        )
        self.assertIn("--add-label", update["args"])
        self.assertEqual(
            update["args"][update["args"].index("--add-label") + 1],
            "human-review",
        )
        self.assertIn("## Human Review Required", update["body"])
        self.assertIn("- **Trigger:** infra change", update["body"])
        self.assertEqual(self.branch_description("feat/x"), "HUMAN_REVIEW: infra change")

    def test_stamp_idempotent_when_already_stamped(self):
        self.install("gh")
        res = self.run_script(
            "--branch",
            "feat/x",
            "--reason",
            "infra change",
            title="[HUMAN REVIEW] Fix thing",
            body="Body text.\n\n## Human Review Required\n\n- **Trigger:** infra change\n",
        )
        self.assertEqual(res.returncode, 0, res.stderr)

        _, update = self.calls()
        self.assertEqual(
            update["args"][update["args"].index("--title") + 1],
            "[HUMAN REVIEW] Fix thing",
        )
        self.assertEqual(
            update["body"].count("## Human Review Required"),
            1,
        )
        self.assertEqual(self.branch_description("feat/x"), "HUMAN_REVIEW: infra change")

    def test_clear_removes_title_prefix_and_unsets_branch_description(self):
        self.install("gh")
        subprocess.run(
            [
                "git",
                "-C",
                self.repo,
                "config",
                "branch.feat/x.description",
                "HUMAN_REVIEW: infra change",
            ],
            check=True,
        )
        res = self.run_script(
            "--branch",
            "feat/x",
            "--clear",
            title="[HUMAN REVIEW] Fix thing",
            body="Body text.",
        )
        self.assertEqual(res.returncode, 0, res.stderr)

        _, update = self.calls()
        self.assertEqual(
            update["args"][update["args"].index("--title") + 1],
            "Fix thing",
        )
        self.assertNotIn("--add-label", update["args"])
        self.assertEqual(self.branch_description("feat/x"), "")

    def test_clear_idempotent_when_title_not_stamped(self):
        self.install("gh")
        res = self.run_script(
            "--branch",
            "feat/x",
            "--clear",
            title="Fix thing",
            body="Body text.",
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        calls = self.calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["args"][:2], ["pr", "view"])
        self.assertEqual(self.branch_description("feat/x"), "")

    def test_custom_cli_and_cli_arg(self):
        self.install("custom-gh")
        res = self.run_script(
            "--branch",
            "feat/x",
            "--cli",
            "custom-gh",
            "--cli-arg=--repo=owner/repo",
            "--reason",
            "security policy",
        )
        self.assertEqual(res.returncode, 0, res.stderr)

        view, update = self.calls()
        self.assertEqual(view["cli"], "custom-gh")
        self.assertEqual(
            view["args"],
            ["--repo=owner/repo", "pr", "view", "7", "--json", "title,body"],
        )
        self.assertEqual(update["cli"], "custom-gh")
        self.assertEqual(update["args"][0], "--repo=owner/repo")

    def test_missing_cli_fails_cleanly(self):
        res = self.run_script("--branch", "feat/x")
        self.assertEqual(res.returncode, 2)
        self.assertIn("GitHub CLI (gh) not found on PATH", res.stderr)

    def test_invalid_cli_fails_cleanly(self):
        res = self.run_script("--branch", "feat/x", "--cli", "/nonexistent/binary")
        self.assertEqual(res.returncode, 2)
        self.assertIn("PR CLI '/nonexistent/binary' not found", res.stderr)


if __name__ == "__main__":
    unittest.main()
