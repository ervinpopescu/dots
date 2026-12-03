import importlib.machinery
import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

SCRIPT_PATH = str(
    Path(__file__).parents[1] / "private_dot_local" / "bin" / "executable_quota-watch"
)
loader = importlib.machinery.SourceFileLoader("quota_watch_bin", SCRIPT_PATH)
spec = importlib.util.spec_from_loader("quota_watch_bin", loader)
assert spec is not None
qw = importlib.util.module_from_spec(spec)
loader.exec_module(qw)


class QuotaWatchTests(unittest.TestCase):
    def test_missing_effective_percent_remaining_degrades_to_zero(self):
        snap = {
            ("codex", "all_models"): ({}, {}),
            ("agy", "gemini"): ({"effectivePercentRemaining": None}, {}),
            # claude omitted completely
        }
        g = {
            "key_ok": False,
            "pct": None,
            "label": "off",
            "reqs": 0,
            "spent": 0.0,
            "recent_429": False,
        }
        model, cx, gem, claude, _ = qw.decide(snap, google=g)
        self.assertEqual((cx, gem, claude), (0, 0, 0))
        self.assertEqual(model, "PAUSE (all low)")

    def test_weekly_codex_quota_prefers_codex_over_low_antigravity(self):
        now = datetime.now(timezone.utc)
        projected_exhaustion = (now + timedelta(days=2)).isoformat()
        reset = (now + timedelta(days=5)).isoformat()
        snap = {
            ("codex", "all_models"): (
                {
                    "effectivePercentRemaining": 23,
                    "runway": {
                        "status": "projected_exhaustion",
                        "projectedExhaustedAt": projected_exhaustion,
                        "limitingWindowId": "weekly",
                    },
                },
                {"weekly": {"resetsAt": reset}},
            ),
            ("agy", "gemini"): ({"effectivePercentRemaining": 2}, {}),
            ("claude", "all_models"): ({"effectivePercentRemaining": 0}, {}),
        }
        google = {
            "key_ok": True,
            "pct": 90,
            "recent_429": False,
            "label": "90%",
            "reqs": 0,
            "spent": 0.0,
        }

        model, *_ = qw.decide(snap, google=google, env={})

        self.assertEqual(model, "openai-codex/gpt-6-luna:high")

    def test_low_codex_and_antigravity_fall_back_to_google(self):
        snap = {
            ("codex", "all_models"): ({"effectivePercentRemaining": 10}, {}),
            ("agy", "gemini"): ({"effectivePercentRemaining": 2}, {}),
            ("claude", "all_models"): ({"effectivePercentRemaining": 0}, {}),
        }
        google = {
            "key_ok": True,
            "pct": 90,
            "recent_429": False,
            "label": "90%",
            "reqs": 0,
            "spent": 0.0,
        }

        model, *_ = qw.decide(snap, google=google, env={})

        self.assertEqual(model, "google/gemini-4-hydrogen:medium")
        self.assertNotEqual(model, qw.GEMINI_FLASH)

    def test_decide_fallback_to_google_and_override(self):
        snap = {
            ("codex", "all_models"): ({"effectivePercentRemaining": 0}, {}),
            ("agy", "gemini"): ({"effectivePercentRemaining": 2}, {}),
            ("claude", "all_models"): ({"effectivePercentRemaining": 0}, {}),
        }
        g_ok = {
            "key_ok": True,
            "pct": 85,
            "label": "85%",
            "reqs": 5,
            "spent": 1.5,
            "recent_429": False,
        }
        model, *_ = qw.decide(snap, google=g_ok, env={})
        self.assertEqual(model, "google/gemini-4-hydrogen:medium")

        model_ov, *_ = qw.decide(
            snap,
            google=g_ok,
            env={"QUOTA_WATCH_GOOGLE_MODEL": "google/gemini-3-8-flash:high"},
        )
        self.assertEqual(model_ov, "google/gemini-3-8-flash:high")

    def test_decide_pause_when_google_unavailable(self):
        snap = {
            ("codex", "all_models"): ({"effectivePercentRemaining": 5}, {}),
            ("agy", "gemini"): ({"effectivePercentRemaining": 5}, {}),
            ("claude", "all_models"): ({"effectivePercentRemaining": 20}, {}),
        }
        for g in [
            {
                "key_ok": False,
                "pct": None,
                "label": "off",
                "reqs": 0,
                "spent": 0.0,
                "recent_429": False,
            },
            {
                "key_ok": True,
                "pct": 0,
                "label": "429",
                "reqs": 1,
                "spent": 0.1,
                "recent_429": True,
            },
            {
                "key_ok": True,
                "pct": 0,
                "label": "0%",
                "reqs": 1000,
                "spent": 10.0,
                "recent_429": False,
            },
        ]:
            model, *_ = qw.decide(snap, google=g, env={})
            self.assertEqual(model, "PAUSE (all low)")

    def test_has_google_key(self):
        with tempfile.TemporaryDirectory() as td:
            auth = Path(td) / "auth.json"
            auth.write_text(json.dumps({"google": {"type": "key", "key": "dummy-val"}}))
            self.assertTrue(qw.has_google_key(auth_path=auth, env={}))

            auth.write_text(json.dumps({"google": {"api_key": ""}}))
            self.assertFalse(qw.has_google_key(auth_path=auth, env={}))
            self.assertTrue(
                qw.has_google_key(auth_path=auth, env={"GEMINI_API_KEY": "dummy-env"})
            )

    def test_jsonl_usage_and_429_parsing(self):
        now = datetime(2026, 11, 28, 17, 0, 0, tzinfo=timezone.utc)
        old_ts = (now - timedelta(days=1)).isoformat().replace("+00:00", "Z")
        today_ts = (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
        recent_ts = (now - timedelta(minutes=3)).isoformat().replace("+00:00", "Z")

        lines = [
            json.dumps(
                {
                    "type": "message",
                    "timestamp": old_ts,
                    "message": {
                        "role": "assistant",
                        "provider": "google",
                        "usage": {"cost": {"total": 5.0}},
                    },
                }
            ),
            json.dumps(
                {
                    "type": "message",
                    "timestamp": today_ts,
                    "message": {
                        "role": "assistant",
                        "provider": "google",
                        "usage": {"cost": {"total": 2.5}},
                    },
                }
            ),
            json.dumps(
                {
                    "type": "message",
                    "timestamp": today_ts,
                    "message": {
                        "role": "assistant",
                        "provider": "openai-codex",
                        "usage": {"cost": {"total": 9.0}},
                    },
                }
            ),
            json.dumps(
                {
                    "type": "message",
                    "timestamp": recent_ts,
                    "message": {
                        "role": "assistant",
                        "provider": "google",
                        "stopReason": "error",
                        "errorMessage": '{"error":{"code":429,"status":"RESOURCE_EXHAUSTED"}}',
                        "usage": {"cost": {"total": 0}},
                    },
                }
            ),
        ]

        with tempfile.TemporaryDirectory() as td:
            sub = Path(td) / "proj"
            sub.mkdir()
            f_today = sub / "today.jsonl"
            f_today.write_text("\n".join(lines) + "\n")

            f_stale = sub / "stale.jsonl"
            f_stale.write_text(lines[1] + "\n")
            stale_mtime = (now - timedelta(days=2)).timestamp()
            os.utime(f_stale, (stale_mtime, stale_mtime))

            usage = qw.scan_google_usage(sessions_dir=td, now=now)
            self.assertEqual(usage["reqs"], 2)
            self.assertAlmostEqual(usage["spent"], 2.5)
            self.assertTrue(usage["recent_429"])

            auth = Path(td) / "auth.json"
            auth.write_text(json.dumps({"google": {"key": "dummy"}}))
            st_429 = qw.google_status(auth_path=auth, sessions_dir=td, env={}, now=now)
            self.assertEqual(st_429["label"], "429")
            self.assertEqual(st_429["pct"], 0)

            # Remove 429 line and verify budget percentage calculation
            f_today.write_text(lines[1] + "\n")
            st_ok = qw.google_status(
                auth_path=auth,
                sessions_dir=td,
                env={"GOOGLE_DAILY_USD": "10", "GOOGLE_RPD": "100"},
                now=now,
            )
            self.assertEqual(st_ok["pct"], 75)
            self.assertEqual(st_ok["label"], "75%")

    def test_google_cache_stats_and_cache_mode(self):
        now = datetime(2026, 11, 28, 17, tzinfo=timezone.utc)
        rows = []
        for model, read, inp, reason in [
            ("m1", 90, 10, "stop"),
            ("m2", 0, 20, "stop"),
            ("m1", 100, 10, "error"),
        ]:
            rows.append(
                json.dumps(
                    {
                        "type": "message",
                        "timestamp": now.isoformat(),
                        "message": {
                            "role": "assistant",
                            "provider": "google",
                            "model": model,
                            "stopReason": reason,
                            "usage": {
                                "input": inp,
                                "cacheRead": read,
                                "cacheWrite": 0,
                                "output": 2,
                            },
                        },
                    }
                )
            )
        with tempfile.TemporaryDirectory() as td:
            file = Path(td) / "session.jsonl"
            file.write_text("\n".join(rows + [rows[0]]) + "\n")
            stats, all_stats, errors, duplicates = qw.scan_google_cache(td)
            self.assertEqual(stats["m1"][0], 1)
            self.assertEqual(all_stats[0], 2)
            self.assertEqual(errors, 1)
            self.assertEqual(duplicates, 1)
            status = qw.google_status(env={}, sessions_dir=td, now=now)
            self.assertAlmostEqual(status["cache_pct"], 100 * 180 / 220)

            # Rolling cache window includes prior-day usage within 24h, but not
            # usage older than 24h. Daily request/spend counters remain separate.
            within = now - timedelta(hours=23)
            outside = now - timedelta(hours=24, seconds=1)
            rolling_rows = []
            for ts, read, inp in ((within, 40, 10), (outside, 900, 100)):
                rolling_rows.append(
                    json.dumps(
                        {
                            "type": "message",
                            "timestamp": ts.isoformat(),
                            "message": {
                                "role": "assistant",
                                "provider": "google",
                                "usage": {"cacheRead": read, "input": inp},
                            },
                        }
                    )
                )
            file.write_text("\n".join(rolling_rows) + "\n")
            rolling_status = qw.google_status(env={}, sessions_dir=td, now=now)
            self.assertAlmostEqual(rolling_status["cache_pct"], 100 * 40 / 50)
            file.write_text("")
            self.assertIsNone(qw.google_status(env={}, sessions_dir=td, now=now)["cache_pct"])

        with (
            patch.object(qw, "snapshot", side_effect=AssertionError("snapshot called")),
            patch.object(qw, "scan_google_cache", return_value=({}, [0, 0, 0, 0, 0], 0, 0)),
            patch.object(qw.sys, "argv", ["quota-watch", "--cache"]),
            redirect_stdout(io.StringIO()),
        ):
            qw.main()

    def test_decide_recovers_from_google_to_codex(self):
        g_ok = {
            "key_ok": True,
            "pct": 80,
            "label": "80%",
            "reqs": 1,
            "spent": 0.1,
            "recent_429": False,
        }
        # Codex recovers into 15-30% band (not at_risk): must switch back to CODEX immediately
        snap_mid = {
            ("codex", "all_models"): ({"effectivePercentRemaining": 20}, {}),
            ("agy", "gemini"): ({"effectivePercentRemaining": 0}, {}),
            ("claude", "all_models"): ({"effectivePercentRemaining": 0}, {}),
        }
        model_mid, *_ = qw.decide(snap_mid, google=g_ok, env={})
        self.assertEqual(model_mid, qw.CODEX)

        # Codex recovers above 30%: also switches back to CODEX
        snap_high = {
            ("codex", "all_models"): ({"effectivePercentRemaining": 35}, {}),
            ("agy", "gemini"): ({"effectivePercentRemaining": 0}, {}),
            ("claude", "all_models"): ({"effectivePercentRemaining": 0}, {}),
        }
        model_high, *_ = qw.decide(snap_high, google=g_ok, env={})
        self.assertEqual(model_high, qw.CODEX)

    def test_planner_state_and_recovery_change_exit(self):
        self.assertEqual(qw.planner_state(6, None), "ok")
        self.assertEqual(qw.planner_state(5, None), "low")
        self.assertEqual(qw.planner_state(5, "ok"), "low")
        self.assertEqual(qw.planner_state(19, "low"), "low")
        self.assertEqual(qw.planner_state(20, "low"), "ok")

        g_ok = {
            "key_ok": True,
            "pct": 90,
            "label": "90%",
            "reqs": 0,
            "spent": 0.0,
            "recent_429": False,
        }

        def make_snap(claude_pct):
            return {
                ("codex", "all_models"): ({"effectivePercentRemaining": 50}, {}),
                ("agy", "gemini"): ({"effectivePercentRemaining": 50}, {}),
                ("claude", "all_models"): (
                    {"effectivePercentRemaining": claude_pct},
                    {},
                ),
            }

        # Drop: ok -> low
        snaps_drop = [make_snap(30), make_snap(5)]
        buf = io.StringIO()
        with (
            patch.object(qw, "snapshot", side_effect=snaps_drop),
            patch.object(qw, "google_status", return_value=g_ok),
            patch.object(qw.time, "sleep"),
            patch.object(qw.sys, "argv", ["quota-watch"]),
            redirect_stdout(buf),
        ):
            qw.main()
        out_drop = buf.getvalue().splitlines()
        self.assertEqual(len(out_drop), 2)
        self.assertIn("baseline model=", out_drop[0])
        self.assertIn("planner=ok", out_drop[0])
        self.assertIn("CHANGE model=", out_drop[1])
        self.assertIn("planner=low", out_drop[1])

        # Recovery: low -> ok (with hysteresis at 15% before hitting 20%)
        snaps_rec = [make_snap(2), make_snap(15), make_snap(20)]
        buf = io.StringIO()
        with (
            patch.object(qw, "snapshot", side_effect=snaps_rec),
            patch.object(qw, "google_status", return_value=g_ok),
            patch.object(qw.time, "sleep"),
            patch.object(qw.sys, "argv", ["quota-watch"]),
            redirect_stdout(buf),
        ):
            qw.main()
        out_rec = buf.getvalue().splitlines()
        self.assertEqual(len(out_rec), 2)
        self.assertIn("baseline model=", out_rec[0])
        self.assertIn("planner=low", out_rec[0])
        self.assertIn("CHANGE model=", out_rec[1])
        self.assertIn("planner=ok", out_rec[1])

    def test_snapshot_and_claude_status_for_rate_limited_payload(self):
        payload = json.dumps(
            {
                "providers": [
                    {
                        "provider": "claude",
                        "windows": [
                            {"id": "five_hour", "percentRemaining": 81},
                            {"id": "seven_day", "percentRemaining": 42},
                        ],
                        "state": {
                            "status": "stale",
                            "stale": True,
                            "error": "Claude quota endpoint rate limited",
                            "retryAfter": "2026-12-03T10:02:39.866Z",
                        },
                        "quotaSemantics": {
                            "effectiveAvailability": [
                                {"scope": "all_models", "status": "unknown"}
                            ]
                        },
                    }
                ]
            }
        )
        fake_proc = type("Proc", (), {"stdout": payload})()
        with (
            patch.object(qw.shutil, "which", return_value="/usr/bin/quota-axi"),
            patch.object(qw.subprocess, "run", return_value=fake_proc),
        ):
            snap = qw.snapshot()
        self.assertEqual(qw.claude_status(snap), (42, True))

    def test_claude_status_stale_without_windows_and_legacy_non_stale(self):
        self.assertEqual(
            qw.claude_status(
                {
                    ("claude", "all_models"): ({"effectivePercentRemaining": None}, {}),
                    ("claude", "_state"): {"stale": True},
                }
            ),
            (None, True),
        )
        self.assertEqual(
            qw.claude_status(
                {("claude", "all_models"): ({"effectivePercentRemaining": 42}, {})}
            ),
            (42, False),
        )

    def test_stale_claude_without_data_does_not_flip_planner_state(self):
        self.assertEqual(qw.planner_state(None, None), "ok")
        self.assertEqual(qw.planner_state(None, "low"), "low")
        self.assertEqual(qw.planner_state(None, "ok"), "ok")

    def test_main_keeps_planner_state_during_stale_missing_claude_data(self):
        g_ok = {
            "key_ok": False,
            "pct": None,
            "label": "off",
            "reqs": 0,
            "spent": 0.0,
            "recent_429": False,
            "cache_pct": None,
        }

        def make_snap(claude_pct=None, stale=False):
            snap = {
                ("codex", "all_models"): ({"effectivePercentRemaining": 50}, {}),
                ("agy", "gemini"): ({"effectivePercentRemaining": 50}, {}),
            }
            if claude_pct is not None or stale:
                snap[("claude", "all_models")] = (
                    {"effectivePercentRemaining": claude_pct},
                    {},
                )
            if stale:
                snap[("claude", "_state")] = {"stale": True}
            return snap

        buf = io.StringIO()
        with (
            patch.object(
                qw, "snapshot", side_effect=[make_snap(30), make_snap(stale=True), make_snap(5)]
            ) as snapshot_mock,
            patch.object(qw, "google_status", return_value=g_ok),
            patch.object(qw.time, "sleep"),
            patch.object(qw.sys, "argv", ["quota-watch"]),
            redirect_stdout(buf),
        ):
            qw.main()
        lines = buf.getvalue().splitlines()
        self.assertEqual(snapshot_mock.call_count, 3)
        self.assertEqual(len(lines), 2)
        self.assertIn("baseline model=", lines[0])
        self.assertIn("claude=30%", lines[0])
        self.assertNotIn("(stale)", lines[0])
        self.assertIn("CHANGE model=", lines[1])
        self.assertIn("claude=5%", lines[1])
        self.assertIn("planner=low", lines[1])

    def test_main_once_displays_stale_claude_window_value(self):
        snap = {
            ("codex", "all_models"): ({"effectivePercentRemaining": 50}, {}),
            ("agy", "gemini"): ({"effectivePercentRemaining": 50}, {}),
            ("claude", "all_models"): (
                {"effectivePercentRemaining": None},
                {"seven_day": {"percentRemaining": 42}},
            ),
            ("claude", "_state"): {"stale": True},
        }
        g_ok = {
            "key_ok": False,
            "pct": None,
            "label": "off",
            "reqs": 0,
            "spent": 0.0,
            "recent_429": False,
            "cache_pct": None,
        }
        buf = io.StringIO()
        with (
            patch.object(qw, "snapshot", return_value=snap) as snapshot_mock,
            patch.object(qw, "google_status", return_value=g_ok),
            patch.object(qw.sys, "argv", ["quota-watch", "--once"]),
            redirect_stdout(buf),
        ):
            qw.main()
        self.assertEqual(snapshot_mock.call_count, 1)
        self.assertIn("claude=42%(stale) planner=ok", buf.getvalue())

    def test_snapshot_prefers_quota_axi_on_path_and_falls_back_to_npx(self):
        payload = json.dumps(
            {
                "providers": [
                    {
                        "provider": "codex",
                        "windows": [{"id": "5h", "resetsAt": "2026-11-28T18:00:00Z"}],
                        "quotaSemantics": {
                            "effectiveAvailability": [
                                {"scope": "all_models", "effectivePercentRemaining": 72}
                            ]
                        },
                    }
                ]
            }
        )
        fake_proc = type("Proc", (), {"stdout": payload})()

        with (
            patch.object(qw.shutil, "which", return_value="/usr/local/bin/quota-axi"),
            patch.object(qw.subprocess, "run", return_value=fake_proc) as run_mock,
        ):
            snap = qw.snapshot()
        self.assertEqual(run_mock.call_args.args[0], ["/usr/local/bin/quota-axi", "--json"])
        self.assertEqual(qw._pct(snap.get(("codex", "all_models"))), 72)

        with (
            patch.object(qw.shutil, "which", return_value=None),
            patch.object(qw.subprocess, "run", return_value=fake_proc) as run_mock,
        ):
            snap = qw.snapshot()
        self.assertEqual(run_mock.call_args.args[0], ["npx", "-y", "quota-axi", "--json"])
        self.assertEqual(qw._pct(snap.get(("codex", "all_models"))), 72)

    def test_default_google_daily_usd_cap_is_50(self):
        self.assertEqual(qw.DEFAULT_GOOGLE_DAILY_USD, 50.0)
        snap_low = {
            ("codex", "all_models"): ({"effectivePercentRemaining": 5}, {}),
            ("agy", "gemini"): ({"effectivePercentRemaining": 5}, {}),
            ("claude", "all_models"): ({"effectivePercentRemaining": 20}, {}),
        }
        env = {"GEMINI_API_KEY": "dummy"}

        with patch.object(
            qw,
            "scan_google_usage",
            return_value={"reqs": 10, "spent": 25.0, "recent_429": False},
        ):
            st_half = qw.google_status(env=env)
        self.assertEqual(st_half["pct"], 50)
        self.assertEqual(st_half["label"], "50%")

        with patch.object(
            qw,
            "scan_google_usage",
            return_value={"reqs": 10, "spent": 50.0, "recent_429": False},
        ):
            st_full = qw.google_status(env=env)
            model, *_ = qw.decide(snap_low, env=env)
        self.assertEqual(st_full["pct"], 0)
        self.assertEqual(st_full["label"], "0%")
        self.assertEqual(model, "PAUSE (all low)")


if __name__ == "__main__":
    unittest.main()
