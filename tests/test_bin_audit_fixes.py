"""Focused regression tests for bin/ and private_dot_local/ audit fixes."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import re
import runpy
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from unittest.mock import patch

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


def load_script_module(rel_path: str, mod_name: str):
    path = REPO_ROOT / rel_path
    loader = importlib.machinery.SourceFileLoader(mod_name, str(path))
    spec = importlib.util.spec_from_loader(mod_name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class RmshitTests(unittest.TestCase):
    def test_trailing_slash_symlink_is_not_traversed(self):
        rmshit = load_script_module("bin/executable_rmshit.py", "rmshit_test")
        self.assertNotIn("~/.mysql~/.npm/", rmshit.FILES)
        self.assertIn("~/.mysql", rmshit.FILES)

        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            home.mkdir()
            target_dir = pathlib.Path(tmp) / "real_target"
            target_dir.mkdir()
            sentinel = target_dir / "keep.txt"
            sentinel.write_text("precious")
            link_path = home / ".npm"
            link_path.symlink_to(target_dir)

            with (
                patch.dict(os.environ, {"HOME": str(home)}),
                patch.object(rmshit, "FILES", ["~/.npm/"]),
                patch.object(rmshit, "GLOBS", []),
            ):
                found = rmshit.get_files_to_remove()
                self.assertEqual(found, [str(link_path)])
                self.assertFalse(found[0].endswith("/"))
                with patch.object(rmshit.sys, "argv", ["rmshit.py", "-y"]):
                    rmshit.main()

            self.assertFalse(link_path.exists())
            self.assertFalse(link_path.is_symlink())
            self.assertTrue(sentinel.exists())


class WtaFpTests(unittest.TestCase):
    def test_excludes_main_and_primary_uses_force_with_lease_and_requires_confirm(self):
        script = REPO_ROOT / "bin/executable_wta-fp"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            mock_bin = tmp_path / "bin"
            mock_bin.mkdir()
            push_log = tmp_path / "pushes.log"

            # Provide a minimal git wrapper to intercept `git push` while delegating others.
            real_git = "/usr/bin/git"
            git_wrapper = mock_bin / "git"
            git_wrapper.write_text(
                f"""#!/bin/bash
if [ "$1" = "push" ]; then
  printf '%s\\n' "$*" >> {json.dumps(str(push_log))}
  exit 0
fi
exec {real_git} "$@"
"""
            )
            git_wrapper.chmod(0o755)

            # Empty fzf stub fallback: remove fzf by using minimal PATH without fzf?
            # We just avoid fzf by creating a failing-lookup or passing via PATH; actually
            # if fzf exists on system, wrap fzf to echo REPO_DIR.
            fzf_wrapper = mock_bin / "fzf"
            repo = tmp_path / "repo"
            wt_feat = tmp_path / "wt-feat"
            wt_master = tmp_path / "wt-master"
            fzf_wrapper.write_text(f"#!/bin/bash\nprintf '%s\\n' {json.dumps(str(repo))}\n")
            fzf_wrapper.chmod(0o755)

            subprocess.run([real_git, "init", "-q", "-b", "main", str(repo)], check=True)
            subprocess.run([real_git, "-C", str(repo), "config", "user.name", "Test"], check=True)
            subprocess.run(
                [real_git, "-C", str(repo), "config", "user.email", "test@example.com"],
                check=True,
            )
            (repo / "a.txt").write_text("hi\n")
            subprocess.run([real_git, "-C", str(repo), "add", "a.txt"], check=True)
            subprocess.run([real_git, "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
            subprocess.run(
                [
                    real_git,
                    "-C",
                    str(repo),
                    "worktree",
                    "add",
                    "-q",
                    "-b",
                    "feat/ok",
                    str(wt_feat),
                ],
                check=True,
            )
            subprocess.run(
                [
                    real_git,
                    "-C",
                    str(repo),
                    "worktree",
                    "add",
                    "-q",
                    "-b",
                    "master",
                    str(wt_master),
                ],
                check=True,
            )

            env = dict(os.environ, PATH=f"{mock_bin}:/usr/bin:/bin")

            # Without -y on non-tty stdin: must fail closed and push nothing.
            res_fail = subprocess.run(
                [str(script), "origin"],
                cwd=str(repo),
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(res_fail.returncode, 0)
            self.assertFalse(push_log.exists())

            # With -y: pushes only feat/ok with --force-with-lease, never main or master.
            res_ok = subprocess.run(
                [str(script), "-y", "origin"],
                cwd=str(repo),
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
            pushes = push_log.read_text().splitlines()
            self.assertEqual(pushes, ["push --force-with-lease origin feat/ok"])


class NotifyAlertTests(unittest.TestCase):
    def test_channel_failure_propagation_and_stdin_creds(self):
        script = REPO_ROOT / "bin/executable_notify-alert.sh"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            mock_bin = tmp_path / "bin"
            mock_bin.mkdir()
            argv_log = tmp_path / "curl_argv.log"
            stdin_log = tmp_path / "curl_stdin.log"

            curl_mock = mock_bin / "curl"
            curl_mock.write_text(
                f"""#!/bin/bash
printf '%s\\n' "$*" > {json.dumps(str(argv_log))}
cat > {json.dumps(str(stdin_log))}
exit "${{MOCK_CURL_RC:-0}}"
"""
            )
            curl_mock.chmod(0o755)

            env = {
                "PATH": f"{mock_bin}:/usr/bin:/bin",
                "HOME": str(tmp_path),
                "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
                "NOTIFY_CHANNELS": "ntfy",
                "NTFY_TOPIC": "test-topic",
                "NTFY_TOKEN": "super-secret-token",
            }

            # Success passes token via -K - stdin, never on argv.
            res = subprocess.run(
                [str(script), "-t", "Alert", "-m", "Hello"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("-K -", argv_log.read_text())
            self.assertIn("--connect-timeout 10", argv_log.read_text())
            self.assertIn("--max-time 30", argv_log.read_text())
            self.assertNotIn("super-secret-token", argv_log.read_text())
            self.assertIn("Authorization: Bearer super-secret-token", stdin_log.read_text())

            # All channels failing exits non-zero.
            res_fail = subprocess.run(
                [str(script), "-t", "Alert", "-m", "Hello"],
                env={**env, "MOCK_CURL_RC": "1"},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(res_fail.returncode, 0)

            # Empty NTFY_TOPIC (no hardcoded default) fails.
            env_no_topic = dict(env)
            del env_no_topic["NTFY_TOPIC"]
            res_no_topic = subprocess.run(
                [str(script), "-m", "Hello"],
                env=env_no_topic,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(res_no_topic.returncode, 0)

            # Missing -t argument fails cleanly.
            res_bad_arg = subprocess.run(
                [str(script), "-t"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(res_bad_arg.returncode, 0)


class SendCmdTmuxTests(unittest.TestCase):
    def test_space_separated_ampm_and_literal_send_keys(self):
        mod = load_script_module("bin/executable_send_cmd_tmux.py", "send_cmd_tmux_test")
        dt = mod.calculate_target_datetime("2:30 pm", "UTC")
        self.assertEqual((dt.hour, dt.minute), (14, 30))

        dt2 = mod.calculate_target_datetime("2 pm", "UTC")
        self.assertEqual((dt2.hour, dt2.minute), (14, 0))

        calls = []
        with patch.object(mod.subprocess, "run", side_effect=lambda cmd, **kw: calls.append(cmd)):
            mod.send_prompt("%5", "Enter; rm -rf /")
        self.assertEqual(
            calls,
            [
                ["tmux", "send-keys", "-l", "-t", "%5", "--", "Enter; rm -rf /"],
                ["tmux", "send-keys", "-t", "%5", "C-m"],
            ],
        )


class ChezmoiReviewTests(unittest.TestCase):
    def test_quoting_xss_escape_and_private_tempfile(self):
        mod = load_script_module("bin/executable_chezmoi-review.py", "chezmoi_review_test")

        def fake_check_output(cmd, **kw):
            if cmd[:2] == ["chezmoi", "status"]:
                return b" M .config/qtile/config.py\n M dir with spaces/it's.conf\n"
            if cmd[:2] == ["chezmoi", "diff"]:
                return (
                    b"diff --git a/dir with spaces/it's.conf b/dir with spaces/it's.conf\n"
                    b"+</SCRIPT><script>alert(1)</script>\n"
                )
            raise AssertionError(cmd)

        buf = io.StringIO()
        with (
            patch.object(mod.subprocess, "check_output", side_effect=fake_check_output),
            redirect_stdout(buf),
        ):
            mod.main()

        out_stdout = buf.getvalue()
        match = re.search(r"artifact at (\S+\.html)", out_stdout)
        self.assertIsNotNone(match)
        html_path = pathlib.Path(match.group(1))
        try:
            self.assertNotEqual(html_path.name, "chezmoi-review.html")
            self.assertEqual(html_path.stat().st_mode & 0o777, 0o600)
            content = html_path.read_text(encoding="utf-8")
            self.assertIn(".config/qtile/config.py", content)
            self.assertNotIn("</SCRIPT>", content)
            self.assertIn(r"\u003c/SCRIPT>", content)
            self.assertIn("shellQuoteHomePath", content)
        finally:
            html_path.unlink(missing_ok=True)


class VolctlTests(unittest.TestCase):
    def _render_linux_script(self) -> str:
        raw = (REPO_ROOT / "bin/executable_volctl.sh.tmpl").read_text(encoding="utf-8")
        # Extract the {{- else }} Linux branch and stitch with header.
        head, rest = raw.split("{{- if .is_macbook }}", 1)
        _mac, linux_tail = rest.split("{{- else }}", 1)
        linux_body, _end = linux_tail.split("{{- end }}", 1)
        return head + linux_body

    def test_strips_percent_and_handles_muted(self):
        script_src = self._render_linux_script()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            script = tmp_path / "volctl.sh"
            script.write_text(script_src)
            script.chmod(0o755)
            mock_bin = tmp_path / "bin"
            mock_bin.mkdir()
            pamixer_log = tmp_path / "pamixer.log"
            dunst_log = tmp_path / "dunst.log"

            (mock_bin / "pamixer").write_text(
                f"""#!/bin/bash
printf '%s\\n' "$*" >> {json.dumps(str(pamixer_log))}
case "$1" in
  --get-volume-human) echo "${{MOCK_HUMAN:-55%}}" ;;
  --get-volume) echo "${{MOCK_VOL:-55}}" ;;
  --get-mute) echo "${{MOCK_MUTE:-false}}" ;;
esac
"""
            )
            (mock_bin / "dunstify").write_text(
                f"""#!/bin/bash
printf '%s\\n' "$*" >> {json.dumps(str(dunst_log))}
"""
            )
            (mock_bin / "pamixer").chmod(0o755)
            (mock_bin / "dunstify").chmod(0o755)

            env = {"PATH": f"{mock_bin}:/usr/bin:/bin", "HOME": str(tmp_path)}
            res = subprocess.run([str(script), "+5%"], env=env, check=True)
            self.assertEqual(res.returncode, 0)
            self.assertIn("--allow-boost -i 5", pamixer_log.read_text())
            self.assertIn("int:value:55 55%", dunst_log.read_text())

            dunst_log.unlink()
            res_m = subprocess.run(
                [str(script), "-5%"],
                env={**env, "MOCK_HUMAN": "muted", "MOCK_VOL": "50", "MOCK_MUTE": "true"},
                check=True,
            )
            self.assertEqual(res_m.returncode, 0)
            dunst_out = dunst_log.read_text()
            self.assertNotIn("int:value:muted", dunst_out)
            self.assertIn("Volume muted", dunst_out)


class CycleDeployAuditTests(unittest.TestCase):
    def test_eof_quits_retry_and_interrupt_avoids_flock_in_handler(self):
        mod = load_script_module("bin/executable_cycle-deploy-branches", "cycle_deploy_test")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)
            subprocess.run(
                ["git", "-C", str(tmp_path), "config", "user.name", "Test"], check=True
            )
            subprocess.run(
                ["git", "-C", str(tmp_path), "config", "user.email", "t@e.com"], check=True
            )
            (tmp_path / "f.txt").write_text("a\n")
            subprocess.run(["git", "-C", str(tmp_path), "add", "f.txt"], check=True)
            subprocess.run(["git", "-C", str(tmp_path), "commit", "-q", "-m", "init"], check=True)
            c1 = subprocess.check_output(
                ["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True
            ).strip()
            (tmp_path / "f.txt").write_text("b\n")
            subprocess.run(["git", "-C", str(tmp_path), "commit", "-qam", "c2"], check=True)
            c2 = subprocess.check_output(
                ["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True
            ).strip()
            # c1 is behind c2: saved_commit=c2, current_commit=c1 -> must NOT be "synced"
            diff_stat = mod.get_commit_difference(str(tmp_path), c2, c1)
            self.assertNotEqual(diff_stat, "synced")
            self.assertIn("behind", diff_stat)

            # EOFError in retry prompt sets choice='q' -> returns 'quit'
            args = mod.create_parser().parse_args([])
            cwd = os.getcwd()
            try:
                os.chdir(tmp_path)
                deployer = mod.CycleDeployer(args)
            finally:
                os.chdir(cwd)

            with patch("builtins.input", side_effect=EOFError):
                res, _dur, _code = deployer.run_step(
                    "fail", "exit 1", False, "feat", str(tmp_path), dict(os.environ)
                )
            self.assertEqual(res, "quit")

            # _handle_interrupt raises KeyboardInterrupt cleanly without calling flock
            with (
                patch.object(mod.fcntl, "flock") as flock_mock,
                self.assertRaises(KeyboardInterrupt),
            ):
                deployer._handle_interrupt(2, None)
            flock_mock.assert_not_called()


class QuotaWatchAuditTests(unittest.TestCase):
    def test_empty_env_vars_and_naive_timestamps(self):
        qw = load_script_module("private_dot_local/bin/executable_quota-watch", "qw_audit_test")
        now = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            auth = tmp_path / "auth.json"
            auth.write_text(json.dumps({"google": {"key": "dummy"}}))
            sessions = tmp_path / "sessions"
            sessions.mkdir()
            (sessions / "s.jsonl").write_text(
                json.dumps(
                    {
                        "type": "message",
                        "timestamp": "2026-11-29T10:00:00",  # naive ISO timestamp
                        "message": {
                            "role": "assistant",
                            "provider": "google",
                            "usage": {"cost": {"total": 25.0}},
                        },
                    }
                )
                + "\n"
            )
            st = qw.google_status(
                auth_path=auth,
                sessions_dir=sessions,
                env={"GOOGLE_DAILY_USD": "", "GOOGLE_RPD": ""},
                now=now,
            )
            self.assertEqual(st["reqs"], 1)
            self.assertEqual(st["pct"], 50)


class TmuxHerdrAuditTests(unittest.TestCase):
    def test_multi_client_attached_count(self):
        mod = runpy.run_path(str(REPO_ROOT / "bin/executable_tmux-herdr"), run_name="th_audit")

        def fake_run(argv, **kw):
            if argv[1:3] == ["list-sessions", "-F"]:
                return "pilot\n"
            if argv[1:3] == ["list-windows", "-t"]:
                return "1\tsh\t1\tlayout\n"
            if argv[1:4] == ["display-message", "-p", "-t"]:
                return "2\n"
            if argv[1:3] == ["list-panes", "-t"]:
                return "0\t1\t/tmp\tzsh\tshell\t80\t24\t0\t0\t79\t23\n"
            raise AssertionError(argv)

        with patch.dict(mod["tmux_snapshot"].__globals__, {"run": fake_run}):
            snap = mod["tmux_snapshot"]("pilot")
        self.assertIs(snap["attached"], True)


class PonytailAuditRegressionTests(unittest.TestCase):
    def test_rmshit_excludes_gnupg_and_defaults_to_no(self):
        rmshit = load_script_module("bin/executable_rmshit.py", "rmshit_audit")
        self.assertNotIn("~/.gnupg", rmshit.FILES)
        with patch("builtins.input", return_value=""):
            self.assertFalse(rmshit.yesno("Remove all?"))

    def test_bin_shebangs_are_portable(self):
        self.assertTrue(
            (REPO_ROOT / "bin/executable_git-update-all")
            .read_text()
            .startswith("#!/usr/bin/env bash\n")
        )
        for py in sorted((REPO_ROOT / "bin").glob("executable_*.py")):
            first = py.read_text().splitlines()[0]
            self.assertNotIn(first, ("#!/bin/python", "#!/usr/bin/python"), f"Non-portable: {py}")

    def test_teriyaki_no_eval_and_pkg_remove_multiselect(self):
        teriyaki = (REPO_ROOT / "bin/executable_teriyaki.sh").read_text()
        self.assertNotIn("eval ", teriyaki)
        pkg_remove = (REPO_ROOT / "bin/executable_pkg_remove_fzf.sh").read_text()
        self.assertIn("pacman -Rns {+1}", pkg_remove)

    def test_dead_scripts_removed_and_aslan_acl_guarded(self):
        self.assertFalse((REPO_ROOT / "bin/executable_dot-backup.sh").exists())
        self.assertFalse((REPO_ROOT / "bin/executable_bt-bat.sh").exists())
        aslan = (REPO_ROOT / "nix/home/profiles/aslan.nix").read_text()
        self.assertIn("id -u libvirt-qemu", aslan)


if __name__ == "__main__":
    unittest.main()
