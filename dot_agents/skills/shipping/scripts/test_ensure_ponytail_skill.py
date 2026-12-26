"""Tests for ensure_ponytail_skill.sh. Run: python3 -m unittest -v

Uses isolated temporary user skill directories and local bare git repositories
via AGENTS_SKILLS_DIR and PONYTAIL_REPO_URL so tests never touch ~/.agents or
make network requests.
"""

import os
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
SCRIPT = os.path.join(HERE, "ensure_ponytail_skill.sh")

SKILLS = (
    "ponytail",
    "ponytail-review",
    "ponytail-audit",
    "ponytail-debt",
    "ponytail-gain",
    "ponytail-help",
)


def _isolated_git_env(**overrides):
    """Return a subprocess env stripped of caller GIT_* and global/system config."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env.update(overrides)
    return env


class EnsurePonytailSkillTest(unittest.TestCase):
    def setUp(self):
        tmp_root = os.path.join(REPO_ROOT, "tmp")
        os.makedirs(tmp_root, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(dir=tmp_root)
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        self.skills_dir = os.path.join(self.tmp, "user-skills")
        self.scratch_tmp = os.path.join(self.tmp, "scratch-tmp")
        os.makedirs(self.scratch_tmp, exist_ok=True)
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin, exist_ok=True)

    def populate_installed_skills(self, names=SKILLS, content_prefix="# Skill "):
        os.makedirs(self.skills_dir, exist_ok=True)
        for name in names:
            skill_dir = os.path.join(self.skills_dir, name)
            os.makedirs(skill_dir, exist_ok=True)
            with open(os.path.join(skill_dir, "SKILL.md"), "w", encoding="utf-8") as handle:
                handle.write(f"{content_prefix}{name}\n")

    def build_local_bare_repo(
        self,
        repo_name="ponytail-remote",
        skill_names=SKILLS,
        extra_files=None,
        symlinks=None,
    ):
        work = os.path.join(self.tmp, f"{repo_name}-work")
        bare = os.path.join(self.tmp, f"{repo_name}.git")
        git_env = _isolated_git_env(
            GIT_AUTHOR_NAME="Test Author",
            GIT_AUTHOR_EMAIL="test@example.com",
            GIT_COMMITTER_NAME="Test Author",
            GIT_COMMITTER_EMAIL="test@example.com",
        )
        subprocess.run(
            ["git", "init", "-q", work],
            env=git_env,
            check=True,
            capture_output=True,
        )
        with open(os.path.join(work, "README.md"), "w", encoding="utf-8") as handle:
            handle.write("# Ponytail test fixture\n")
        for skill in skill_names:
            sdir = os.path.join(work, "skills", skill)
            os.makedirs(sdir, exist_ok=True)
            with open(os.path.join(sdir, "SKILL.md"), "w", encoding="utf-8") as handle:
                handle.write(f"---\nname: {skill}\n---\n\n# {skill}\n")
        for rel_path, body in (extra_files or {}).items():
            full_path = os.path.join(work, rel_path)
            os.makedirs(os.path.dirname(full_path), exist_ok=True)
            with open(full_path, "wb") as handle:
                handle.write(body if isinstance(body, bytes) else body.encode("utf-8"))
        for rel_link, target in (symlinks or {}).items():
            full_link = os.path.join(work, rel_link)
            os.makedirs(os.path.dirname(full_link), exist_ok=True)
            os.symlink(target, full_link)

        subprocess.run(
            ["git", "-C", work, "add", "-f", "-A"],
            env=git_env,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", work, "commit", "-q", "-m", "initial"],
            env=git_env,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "clone", "-q", "--bare", work, bare],
            env=git_env,
            check=True,
            capture_output=True,
        )
        return f"file://{bare}"

    def run_ensure(self, repo_url=None, skills_dir=None, prepend_bin=False):
        env = _isolated_git_env(
            AGENTS_SKILLS_DIR=skills_dir or self.skills_dir,
            TMPDIR=self.scratch_tmp,
        )
        if repo_url is not None:
            env["PONYTAIL_REPO_URL"] = repo_url
        else:
            env.pop("PONYTAIL_REPO_URL", None)
        if prepend_bin:
            env["PATH"] = self.bin + os.pathsep + env.get("PATH", "")

        proc = subprocess.run(
            ["bash", SCRIPT],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr

    def test_already_installed_fast_path_makes_zero_git_calls(self):
        self.populate_installed_skills()
        git_log = os.path.join(self.tmp, "git-calls.log")
        fake_git = os.path.join(self.bin, "git")
        with open(fake_git, "w", encoding="utf-8") as handle:
            handle.write(f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{git_log}'\nexit 99\n")
        os.chmod(fake_git, 0o755)

        code, out, err = self.run_ensure(
            repo_url="https://invalid.example.test/unreachable.git",
            prepend_bin=True,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(out, f"ponytail skill ok ({self.skills_dir}/ponytail/SKILL.md)\n")
        self.assertEqual(err, "")
        self.assertFalse(os.path.exists(git_log))

    def test_auto_installs_missing_skills_from_local_bare_repo_and_cleans_tmp(self):
        repo_url = self.build_local_bare_repo()
        self.assertFalse(os.path.exists(self.skills_dir))

        code, out, err = self.run_ensure(repo_url=repo_url)
        self.assertEqual(code, 0, err)
        self.assertEqual(out, f"ponytail skill ok ({self.skills_dir}/ponytail/SKILL.md)\n")
        for skill in SKILLS:
            skill_md = os.path.join(self.skills_dir, skill, "SKILL.md")
            self.assertTrue(os.path.isfile(skill_md), skill)
            with open(skill_md, encoding="utf-8") as handle:
                self.assertIn(f"name: {skill}", handle.read())
        self.assertEqual(os.listdir(self.scratch_tmp), [])

    def test_repairs_partial_or_empty_install_without_nested_dirs(self):
        # Install 5 of 6 skills (ponytail-debt missing) and leave stale text in ponytail.
        partial = [s for s in SKILLS if s != "ponytail-debt"]
        self.populate_installed_skills(names=partial, content_prefix="stale ")
        repo_url = self.build_local_bare_repo()

        code, out, err = self.run_ensure(repo_url=repo_url)
        self.assertEqual(code, 0, err)
        self.assertIn("ponytail skill ok", out)
        for skill in SKILLS:
            skill_md = os.path.join(self.skills_dir, skill, "SKILL.md")
            self.assertTrue(os.path.isfile(skill_md), skill)
            self.assertFalse(os.path.exists(os.path.join(self.skills_dir, skill, skill)))
            with open(skill_md, encoding="utf-8") as handle:
                self.assertIn(f"name: {skill}", handle.read())

        # Empty SKILL.md also triggers repair rather than passing fast-path.
        empty_md = os.path.join(self.skills_dir, "ponytail-help", "SKILL.md")
        with open(empty_md, "w", encoding="utf-8") as handle:
            handle.write("")
        code2, _, err2 = self.run_ensure(repo_url=repo_url)
        self.assertEqual(code2, 0, err2)
        self.assertGreater(os.path.getsize(empty_md), 0)

    def test_refuses_clone_with_exe_dll_or_symlink_payload(self):
        for label, extra, links in (
            ("exe", {"tools/helper.exe": b"MZ"}, None),
            ("dll", {"skills/ponytail/payload.DLL": b"MZ"}, None),
            ("symlink", None, {"skills/ponytail/extra.md": "/etc/hosts"}),
        ):
            target_dir = os.path.join(self.tmp, f"skills-{label}")
            repo_url = self.build_local_bare_repo(
                repo_name=f"bad-{label}",
                extra_files=extra,
                symlinks=links,
            )
            code, _, err = self.run_ensure(repo_url=repo_url, skills_dir=target_dir)
            self.assertEqual(code, 1, (label, err))
            self.assertIn("Refusing to install ponytail", err)
            self.assertFalse(os.path.exists(os.path.join(target_dir, "ponytail", "SKILL.md")))
            self.assertEqual(os.listdir(self.scratch_tmp), [])

    def test_fails_when_repo_unreachable_or_missing_skill_md(self):
        missing_repo = f"file://{os.path.join(self.tmp, 'missing-repo.git')}"
        code, _, err = self.run_ensure(repo_url=missing_repo)
        self.assertEqual(code, 1)
        self.assertIn("Failed to clone ponytail repository", err)
        self.assertEqual(os.listdir(self.scratch_tmp), [])

        no_ponytail_repo = self.build_local_bare_repo(
            repo_name="no-ponytail",
            skill_names=(),
        )
        code2, _, err2 = self.run_ensure(repo_url=no_ponytail_repo)
        self.assertEqual(code2, 1)
        self.assertIn("missing skills/ponytail/SKILL.md", err2)
        self.assertFalse(os.path.exists(self.skills_dir))

        missing_companion_repo = self.build_local_bare_repo(
            repo_name="no-companion",
            skill_names=("ponytail",),
        )
        code3, _, err3 = self.run_ensure(repo_url=missing_companion_repo)
        self.assertEqual(code3, 1)
        self.assertIn("missing skills/ponytail-review/SKILL.md", err3)
        self.assertFalse(os.path.exists(self.skills_dir))


if __name__ == "__main__":
    unittest.main()
