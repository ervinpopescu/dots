import http.client
import importlib.machinery
import importlib.util
import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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

        self.assertEqual(model, "openai-codex/gpt-6.2-sol:medium")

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

        self.assertEqual(model, "google/gemini-helium:high")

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
        self.assertEqual(model, "google/gemini-helium:high")

        model_ov, *_ = qw.decide(
            snap,
            google=g_ok,
            env={"QUOTA_WATCH_GOOGLE_MODEL": "google/gemini-4-neon:high"},
        )
        self.assertEqual(model_ov, "google/gemini-4-neon:high")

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
            qw.claude_status({("claude", "all_models"): ({"effectivePercentRemaining": 42}, {})}),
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

    def test_decide_prefers_antigravity_before_codex(self):
        snap = {
            ("codex", "all_models"): ({"effectivePercentRemaining": 80}, {}),
            ("agy", "gemini"): ({"effectivePercentRemaining": 50}, {}),
            ("claude", "all_models"): ({"effectivePercentRemaining": 50}, {}),
        }
        g_off = {
            "key_ok": False,
            "pct": None,
            "label": "off",
            "reqs": 0,
            "spent": 0.0,
            "recent_429": False,
        }
        model, cx, gem, _, _ = qw.decide(snap, google=g_off, env={})
        self.assertEqual(model, "antigravity/gemini-helium:high")
        self.assertEqual((cx, gem), (80, 50))

        # At 15%, 16%, 19%, 19.5%, 20%, and 20.0% Antigravity (inclusive 20% cutoff), falls back to Codex
        for pct in (15, 16, 19, 19.5, 20, 20.0):
            snap[("agy", "gemini")] = ({"effectivePercentRemaining": pct}, {})
            model_low, _, gem_val, _, _ = qw.decide(snap, google=g_off, env={})
            self.assertEqual(model_low, qw.CODEX, f"pct={pct}")
            line = qw.format_status_line(snap, model_low, 80, gem_val, 50, g_off, "ok")
            self.assertIn("gemini_low", qw.parse_low_alerts(line), f"pct={pct}")

        # Above 20% (20.5%, 21%), recommends primary Gemini worker and does not trigger gemini_low
        for pct in (20.5, 21):
            snap[("agy", "gemini")] = ({"effectivePercentRemaining": pct}, {})
            model_ok, _, gem_ok, _, _ = qw.decide(snap, google=g_off, env={})
            self.assertEqual(model_ok, qw.GEMINI, f"pct={pct}")
            line_ok = qw.format_status_line(snap, model_ok, 80, gem_ok, 50, g_off, "ok")
            self.assertNotIn("gemini_low", qw.parse_low_alerts(line_ok), f"pct={pct}")

        # When Antigravity is at_risk (imminent exhaustion), falls back to Codex
        now = datetime.now(timezone.utc)
        snap[("agy", "gemini")] = (
            {
                "effectivePercentRemaining": 60,
                "runway": {
                    "projectedExhaustedAt": (now + timedelta(hours=1)).isoformat(),
                    "limitingWindowId": "gemini_5h",
                },
            },
            {"gemini_5h": {"resetsAt": (now + timedelta(hours=4)).isoformat()}},
        )
        model_risk, *_ = qw.decide(snap, google=g_off, env={})
        self.assertEqual(model_risk, "openai-codex/gpt-6.2-sol:medium")

    def test_stale_agy_preserves_window_values_and_claude_gpt_pool(self):
        windows = {
            "gemini_5h": {"percentRemaining": 84},
            "gemini_weekly": {"percentRemaining": 70},
            "claude_gpt_5h": {"percentRemaining": 100},
            "claude_gpt_weekly": {"percentRemaining": 95},
        }
        snap = {
            ("codex", "all_models"): ({"effectivePercentRemaining": 21}, {}),
            ("agy", "gemini"): (
                {"effectivePercentRemaining": None, "boundedBy": ["gemini_5h", "gemini_weekly"]},
                windows,
            ),
            ("agy", "claude_gpt"): (
                {
                    "effectivePercentRemaining": None,
                    "boundedBy": ["claude_gpt_5h", "claude_gpt_weekly"],
                },
                windows,
            ),
            ("agy", "_windows"): windows,
            ("agy", "_state"): {"stale": True, "error": "Antigravity/agy is not running"},
            ("claude", "all_models"): ({"effectivePercentRemaining": 30}, {}),
        }
        g_off = {
            "key_ok": False,
            "pct": None,
            "label": "off",
            "reqs": 0,
            "spent": 0.0,
            "recent_429": False,
            "cache_pct": None,
        }
        self.assertEqual(qw.agy_status(snap), (70, True))
        self.assertEqual(qw.agy_status(snap, scope="claude_gpt"), (95, True))
        model, _, gem, _, _ = qw.decide(snap, google=g_off, env={})
        self.assertEqual(gem, 70)
        self.assertEqual(model, "antigravity/gemini-helium:high")

        buf = io.StringIO()
        with (
            patch.object(qw, "snapshot", return_value=snap),
            patch.object(qw, "google_status", return_value=g_off),
            patch.object(qw.sys, "argv", ["quota-watch", "--once"]),
            redirect_stdout(buf),
        ):
            qw.main()
        out = buf.getvalue()
        self.assertIn("gemini=70%(stale)", out)
        self.assertIn("agy_claude=95%(stale)", out)

        # Even if effectiveAvailability is omitted when stale, _windows fallback works
        snap_no_entry = {
            ("codex", "all_models"): ({"effectivePercentRemaining": 21}, {}),
            ("agy", "_windows"): windows,
            ("agy", "_state"): {"stale": True},
            ("claude", "all_models"): ({"effectivePercentRemaining": 30}, {}),
        }
        self.assertEqual(qw.agy_status(snap_no_entry), (70, True))
        model2, _, gem2, _, _ = qw.decide(snap_no_entry, google=g_off, env={})
        self.assertEqual((model2, gem2), ("antigravity/gemini-helium:high", 70))

        # Stale agy with no windows degrades cleanly to Codex without crashing
        snap_empty_stale = {
            ("codex", "all_models"): ({"effectivePercentRemaining": 40}, {}),
            ("agy", "gemini"): ({"effectivePercentRemaining": None}, {}),
            ("agy", "_state"): {"stale": True},
            ("claude", "all_models"): ({"effectivePercentRemaining": 30}, {}),
        }
        model3, _, gem3, _, _ = qw.decide(snap_empty_stale, google=g_off, env={})
        self.assertIsNone(gem3)
        self.assertEqual(model3, "openai-codex/gpt-6.2-sol:medium")

    def test_cached_mode_and_hooks_debounce_and_threshold_crossing(self):
        snap_ok = {
            ("codex", "all_models"): ({"effectivePercentRemaining": 60}, {}),
            ("agy", "gemini"): ({"effectivePercentRemaining": 75}, {}),
            ("claude", "all_models"): ({"effectivePercentRemaining": 55}, {}),
        }
        snap_low = {
            ("codex", "all_models"): ({"effectivePercentRemaining": 60}, {}),
            ("agy", "gemini"): ({"effectivePercentRemaining": 15}, {}),
            ("claude", "all_models"): ({"effectivePercentRemaining": 55}, {}),
        }
        g_off = {
            "key_ok": False,
            "pct": None,
            "label": "off",
            "reqs": 0,
            "spent": 0.0,
            "recent_429": False,
            "cache_pct": None,
        }

        with tempfile.TemporaryDirectory() as td:
            env = {"XDG_RUNTIME_DIR": td, "QUOTA_WATCH_REFRESH_SECS": "600"}
            t0 = 1_700_000_000.0
            with (
                patch.object(qw, "snapshot", return_value=snap_ok) as snap_mock,
                patch.object(qw, "google_status", return_value=g_off),
            ):
                # SessionStart writes 180s cache and returns Antigravity protojson
                out_start = qw.run_hook(
                    "agy-session-start",
                    stdin_text=json.dumps({"conversationId": "conv-1"}),
                    env=env,
                    now=t0,
                )
                parsed = json.loads(out_start)
                msg = parsed["injectSteps"][0]["systemMessage"]["systemMessage"]
                self.assertIn("model=antigravity/gemini-helium:high", msg)
                self.assertEqual(snap_mock.call_count, 1)

                # Cache file exists with mode 0600 and --cached reuses it
                cache_path = qw.cache_file_path(env)
                self.assertEqual(cache_path.stat().st_mode & 0o777, 0o600)
                os.utime(cache_path, (t0, t0))
                self.assertEqual(qw.cached_baseline(env=env, now=t0 + 30), msg)
                self.assertEqual(snap_mock.call_count, 1)

                # PreInvocation with invocationNum > 0 is always a fast {} no-op
                out_mid = qw.run_hook(
                    "agy-pre-invocation",
                    stdin_text=json.dumps({"conversationId": "conv-1", "invocationNum": 2}),
                    env=env,
                    now=t0 + 1000,
                )
                self.assertEqual(out_mid, "{}")
                self.assertEqual(snap_mock.call_count, 1)

                # PreInvocation invocationNum == 0 within debounce window is {} no-op
                out_debounced = qw.run_hook(
                    "agy-pre-invocation",
                    stdin_text=json.dumps({"conversationId": "conv-1", "invocationNum": 0}),
                    env=env,
                    now=t0 + 60,
                )
                self.assertEqual(out_debounced, "{}")
                self.assertEqual(snap_mock.call_count, 1)

                # If shared cache updates with a newly crossed low threshold, fires immediately
                low_line = qw.format_status_line(
                    snap_low, "openai-codex/gpt-6.2-sol:medium", 60, 15, 55, g_off, "ok"
                )
                qw.write_text_atomic(cache_path, low_line + "\n")
                os.utime(cache_path, (t0 + 120, t0 + 120))
                out_alert = qw.run_hook(
                    "agy-pre-invocation",
                    stdin_text=json.dumps({"conversationId": "conv-1", "invocationNum": 0}),
                    env=env,
                    now=t0 + 125,
                )
                alert_msg = json.loads(out_alert)["injectSteps"][0]["systemMessage"][
                    "systemMessage"
                ]
                self.assertIn("gemini=15%", alert_msg)
                self.assertEqual(snap_mock.call_count, 1)

                # Same alert does not re-fire on next turn within debounce window
                out_repeat = qw.run_hook(
                    "agy-pre-invocation",
                    stdin_text=json.dumps({"conversationId": "conv-1", "invocationNum": 0}),
                    env=env,
                    now=t0 + 130,
                )
                self.assertEqual(out_repeat, "{}")

                # After debounce interval (600s), refreshes cleanly
                out_periodic = qw.run_hook(
                    "agy-pre-invocation",
                    stdin_text=json.dumps({"conversationId": "conv-1", "invocationNum": 0}),
                    env=env,
                    now=t0 + 800,
                )
                self.assertIn("injectSteps", json.loads(out_periodic))
                self.assertEqual(snap_mock.call_count, 2)
                os.utime(cache_path, (t0 + 800, t0 + 800))

                # Omitted invocationNum (protojson default 0) is treated as turn start
                out_omitted = qw.run_hook(
                    "agy-pre-invocation",
                    stdin_text=json.dumps({"conversationId": "conv-1"}),
                    env=env,
                    now=t0 + 1500,
                )
                self.assertIn("injectSteps", json.loads(out_omitted))
                self.assertEqual(snap_mock.call_count, 3)

                # Malformed or empty payload on agy-pre-invocation is skipped safely
                self.assertEqual(
                    qw.run_hook("agy-pre-invocation", stdin_text="", env=env, now=t0 + 2500),
                    "{}",
                )
                self.assertEqual(
                    qw.run_hook(
                        "agy-pre-invocation", stdin_text="not-json", env=env, now=t0 + 2500
                    ),
                    "{}",
                )
                self.assertEqual(snap_mock.call_count, 3)

            # Text hooks (Claude / Codex) + fail-open behavior
            with (
                patch.object(qw, "snapshot", return_value=snap_ok),
                patch.object(qw, "google_status", return_value=g_off),
            ):
                os.utime(qw.cache_file_path(env), (t0 + 800, t0 + 800))
                txt_start = qw.run_hook(
                    "text-session-start",
                    stdin_text=json.dumps({"session_id": "sess-1"}),
                    env=env,
                    now=t0 + 810,
                )
                self.assertIn("baseline model=", txt_start)
                txt_debounced = qw.run_hook(
                    "text-periodic",
                    stdin_text=json.dumps({"session_id": "sess-1"}),
                    env=env,
                    now=t0 + 820,
                )
                self.assertEqual(txt_debounced, "")

            # Fail-open when snapshot raises and cache is missing
            with tempfile.TemporaryDirectory() as td_fail:
                fail_env = {"XDG_RUNTIME_DIR": td_fail}
                with patch.object(qw, "snapshot", side_effect=RuntimeError("boom")):
                    self.assertEqual(
                        qw.run_hook("agy-session-start", stdin_text="not-json", env=fail_env),
                        "{}",
                    )
                    self.assertEqual(
                        qw.run_hook("text-session-start", stdin_text="", env=fail_env),
                        "",
                    )

    def test_google_usage_payload_schema_limits_429_and_no_key(self):
        now = datetime(2026, 12, 27, 15, 30, 0, tzinfo=timezone.utc)
        env = {
            "GEMINI_API_KEY": "secret-key-value",
            "GOOGLE_DAILY_USD": "50",
            "GOOGLE_RPD": "100",
        }
        with patch.object(
            qw,
            "scan_google_usage",
            return_value={
                "reqs": 25,
                "spent": 12.27,
                "recent_429": False,
                "cache_read": 0,
                "prompt_tokens": 0,
            },
        ):
            payload = qw.google_usage_payload(env=env, now=now)
        self.assertEqual(payload["version"], 1)
        self.assertEqual(len(payload["accounts"]), 1)
        acct = payload["accounts"][0]
        self.assertEqual(acct["id"], "google-api")
        self.assertEqual(acct["label"], "Google API ($12.27 of $50 today)")
        self.assertEqual(acct["providerInstanceId"], "pi")
        self.assertEqual(
            acct["windows"],
            [
                {
                    "id": "daily",
                    "kind": "other",
                    "label": "Daily budget",
                    "usedPercent": 25,
                    "resetsAt": "2026-12-28T00:00:00Z",
                },
                {
                    "id": "requests",
                    "kind": "other",
                    "label": "Daily requests (25 of 100)",
                    "usedPercent": 25,
                    "resetsAt": "2026-12-28T00:00:00Z",
                },
            ],
        )
        self.assertNotIn("secret-key-value", json.dumps(payload))

        # Clamp usedPercent to 0..100
        with patch.object(
            qw,
            "scan_google_usage",
            return_value={
                "reqs": 200,
                "spent": 99.0,
                "recent_429": False,
                "cache_read": 0,
                "prompt_tokens": 0,
            },
        ):
            over = qw.google_usage_payload(env=env, now=now)["accounts"][0]["windows"]
        self.assertEqual([w["usedPercent"] for w in over], [100, 100])

        with patch.object(
            qw,
            "scan_google_usage",
            return_value={
                "reqs": -1,
                "spent": -5.0,
                "recent_429": False,
                "cache_read": 0,
                "prompt_tokens": 0,
            },
        ):
            under = qw.google_usage_payload(env=env, now=now)["accounts"][0]["windows"]
        self.assertEqual([w["usedPercent"] for w in under], [0, 0])

        # Omit windows when their limits are disabled
        with patch.object(
            qw,
            "scan_google_usage",
            return_value={
                "reqs": 5,
                "spent": 1.0,
                "recent_429": False,
                "cache_read": 0,
                "prompt_tokens": 0,
            },
        ):
            only_rpd = qw.google_usage_payload(
                env={"GEMINI_API_KEY": "x", "GOOGLE_DAILY_USD": "0", "GOOGLE_RPD": "100"},
                now=now,
            )
            only_usd = qw.google_usage_payload(
                env={"GEMINI_API_KEY": "x", "GOOGLE_DAILY_USD": "50", "GOOGLE_RPD": "0"},
                now=now,
            )
        self.assertEqual([w["id"] for w in only_rpd["accounts"][0]["windows"]], ["requests"])
        self.assertEqual([w["id"] for w in only_usd["accounts"][0]["windows"]], ["daily"])

        # Recent 429 forces 100% used and mentions 429 in labels
        with patch.object(
            qw,
            "scan_google_usage",
            return_value={
                "reqs": 1,
                "spent": 0.1,
                "recent_429": True,
                "cache_read": 0,
                "prompt_tokens": 0,
            },
        ):
            limited = qw.google_usage_payload(env=env, now=now)["accounts"][0]
        self.assertIn("429", limited["label"])
        for w in limited["windows"]:
            self.assertEqual(w["usedPercent"], 100)
            self.assertIn("429", w["label"])

        # Missing Google key returns empty accounts list
        with patch.object(qw, "has_google_key", return_value=False):
            empty = qw.google_usage_payload(env={}, now=now)
        self.assertEqual(empty, {"version": 1, "accounts": []})

    def test_usage_http_server_guards_cache_and_errors(self):
        calls = []
        should_fail = False
        sample = {
            "version": 1,
            "accounts": [
                {
                    "id": "google-api",
                    "label": "Google API ($1.00 of $50 today)",
                    "providerInstanceId": "pi",
                    "windows": [
                        {
                            "id": "daily",
                            "kind": "other",
                            "label": "Daily budget",
                            "usedPercent": 2,
                        }
                    ],
                }
            ],
        }

        def fake_payload():
            calls.append(1)
            if should_fail:
                raise RuntimeError("/secret/path/leak")
            return sample

        server = qw.make_usage_server(port=0, payload_fn=fake_payload, cache_ttl=60)
        host, port = server.server_address
        self.assertEqual(host, "127.0.0.1")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:

            def request(method, path, host_header=None):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    headers = {"Accept": "application/json"}
                    if host_header is not None:
                        headers["Host"] = host_header
                    conn.request(method, path, headers=headers)
                    resp = conn.getresponse()
                    return resp.status, resp.read().decode("utf-8")
                finally:
                    conn.close()

            status, body = request("GET", "/usage.json", f"127.0.0.1:{port}")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), sample)
            status, body = request("GET", "/usage.json", f"localhost:{port}")
            self.assertEqual(status, 200)
            self.assertEqual(len(calls), 1)

            status, _ = request("GET", "/other", f"127.0.0.1:{port}")
            self.assertEqual(status, 404)
            status, _ = request("GET", "/usage.json?x=1", f"127.0.0.1:{port}")
            self.assertEqual(status, 404)
            status, _ = request("POST", "/usage.json", f"127.0.0.1:{port}")
            self.assertEqual(status, 405)
            status, _ = request("HEAD", "/usage.json", f"127.0.0.1:{port}")
            self.assertEqual(status, 405)
            status, _ = request("GET", "/usage.json", f"evil.example:{port}")
            self.assertEqual(status, 403)
            status, _ = request("GET", "/usage.json", "127.0.0.1:1")
            self.assertEqual(status, 403)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        # Error returns 500 with no leaked details and never serves stale data
        should_fail = True
        server = qw.make_usage_server(port=0, payload_fn=fake_payload, cache_ttl=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request("GET", "/usage.json", headers={"Host": f"127.0.0.1:{port}"})
                resp = conn.getresponse()
                body = resp.read().decode("utf-8")
                self.assertEqual(resp.status, 500)
                self.assertNotIn("/secret/path/leak", body)
                self.assertNotIn("google-api", body)
            finally:
                conn.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_usage_peer_cli_validation(self):
        port, peers = qw.parse_serve_args(
            [
                "--port",
                "18000",
                "--peer",
                "aslan=http://127.0.0.1:17376/usage.json",
                "--peer-host",
                "127.0.0.1:17374",
                "--peer",
                "http://localhost:17377/usage.json",
            ]
        )
        self.assertEqual(port, 18000)
        self.assertEqual(
            peers,
            [
                {
                    "label": "aslan",
                    "host": "127.0.0.1:17374",
                    "port": 17376,
                    "path": "/usage.json",
                },
                {
                    "label": "peer-17377",
                    "host": "localhost:17377",
                    "port": 17377,
                    "path": "/usage.json",
                },
            ],
        )

        # Distinct forwarded ports may share the same remote --peer-host header
        _, shared_host_peers = qw.parse_serve_args(
            [
                "--peer",
                "aslan=http://127.0.0.1:17376/usage.json",
                "--peer-host",
                "127.0.0.1:17374",
                "--peer",
                "lenovo=http://127.0.0.1:17377/usage.json",
                "--peer-host",
                "127.0.0.1:17374",
            ]
        )
        self.assertEqual([p["host"] for p in shared_host_peers], ["127.0.0.1:17374"] * 2)

        invalid_cases = [
            ["--peer"],
            ["--peer", "https://127.0.0.1:17376/usage.json"],
            ["--peer", "http://example.com:17376/usage.json"],
            ["--peer", "http://127.0.0.1/usage.json"],
            ["--peer", "http://user@127.0.0.1:17376/usage.json"],
            ["--peer", "http://127.0.0.1:17376/usage.json?x=1"],
            ["--peer", "http://127.0.0.1:17376/usage.json#f"],
            ["--peer", "http://127.0.0.1:17376"],
            ["--peer", "local=http://127.0.0.1:17376/usage.json"],
            ["--peer", "bad label=http://127.0.0.1:17376/usage.json"],
            ["--peer", "bad,lbl=http://127.0.0.1:17376/usage.json"],
            [
                "--peer",
                "a=http://127.0.0.1:17376/usage.json",
                "--peer",
                "A=http://127.0.0.1:17377/usage.json",
            ],
            [
                "--peer",
                "a=http://127.0.0.1:17376/usage.json",
                "--peer",
                "b=http://127.0.0.1:17376/usage.json",
            ],
            [
                "--peer",
                "a=http://127.0.0.1:17376/usage.json",
                "--peer",
                "b=http://localhost:17376/usage.json",
            ],
            ["--peer", "http://127.0.0.1:17374/usage.json"],
            ["--port", "18000", "--peer", "http://localhost:18000/usage.json"],
            ["--peer-host", "127.0.0.1:17374"],
            [
                "--peer",
                "http://127.0.0.1:17376/usage.json",
                "--peer-host",
                "127.0.0.1:17374",
                "--peer-host",
                "127.0.0.1:17375",
            ],
            ["--peer", "http://127.0.0.1:17376/usage.json", "--peer-host", "evil.example:80"],
            [
                "--peer",
                "http://127.0.0.1:17376/usage.json",
                "--peer-host",
                "127.0.0.1:17374\r\nX: 1",
            ],
            ["--peer", "http://127.0.0.1:17376/usage.json", "--peer-host", "127.0.0.1:99999"],
            ["--port", "18000", "--port", "18001"],
            ["--bogus"],
        ]
        for argv in invalid_cases:
            with self.assertRaises(ValueError, msg=f"expected ValueError for {argv!r}"):
                qw.parse_serve_args(argv)

    def test_usage_peer_aggregation_and_degradation(self):
        now = datetime(2026, 12, 30, 20, 0, 0, tzinfo=timezone.utc)
        reset = "2026-12-31T00:00:00Z"

        def make_payload(spent, reqs, cap="50", rpd="10000", rl=False, when=now):
            env = {"GEMINI_API_KEY": "k", "GOOGLE_DAILY_USD": cap, "GOOGLE_RPD": rpd}
            with patch.object(
                qw,
                "scan_google_usage",
                return_value={
                    "reqs": reqs,
                    "spent": spent,
                    "recent_429": rl,
                    "cache_read": 0,
                    "prompt_tokens": 0,
                },
            ):
                return qw.google_usage_payload(env=env, now=when)

        local = make_payload(9.93, 229)
        peer = make_payload(39.02, 692)
        merged, degraded = qw.merge_usage_payloads(local, [("aslan", peer)], now=now)
        self.assertFalse(degraded)
        self.assertEqual(set(merged.keys()), {"version", "accounts"})
        self.assertEqual(merged["version"], 1)
        acct = merged["accounts"][0]
        self.assertEqual(set(acct.keys()), {"id", "label", "providerInstanceId", "windows"})
        self.assertEqual(acct["label"], "Google API ($48.95 of $100 today)")
        self.assertEqual(
            acct["windows"],
            [
                {
                    "id": "daily",
                    "kind": "other",
                    "label": "Daily budget",
                    "usedPercent": 49,
                    "resetsAt": reset,
                },
                {
                    "id": "requests",
                    "kind": "other",
                    "label": "Daily requests (921 of 10000)",
                    "usedPercent": 9,
                    "resetsAt": reset,
                },
                {
                    "id": "host-local",
                    "kind": "other",
                    "label": "local ($9.93 of $50, 229 reqs)",
                    "usedPercent": 20,
                    "resetsAt": reset,
                },
                {
                    "id": "host-aslan",
                    "kind": "other",
                    "label": "aslan ($39.02 of $50, 692 reqs)",
                    "usedPercent": 78,
                    "resetsAt": reset,
                },
            ],
        )

        # Decimal precision (no binary float drift) and shared min RPD
        dec_merged, _ = qw.merge_usage_payloads(
            make_payload(0.10, 10, cap="50.50", rpd="10000"),
            [("aslan", make_payload(0.20, 20, cap="50.25", rpd="5000"))],
            now=now,
        )
        self.assertEqual(
            dec_merged["accounts"][0]["label"], "Google API ($0.30 of $100.75 today)"
        )
        self.assertEqual(
            dec_merged["accounts"][0]["windows"][1]["label"], "Daily requests (30 of 5000)"
        )

        # Peer 429 propagates to combined windows and peer breakdown only
        rl_merged, rl_deg = qw.merge_usage_payloads(
            local, [("aslan", make_payload(39.02, 692, rl=True))], now=now
        )
        self.assertFalse(rl_deg)
        rl_acct = rl_merged["accounts"][0]
        self.assertEqual(rl_acct["label"], "Google API ($48.95 of $100 today, 429 rate limited)")
        by_id = {w["id"]: w for w in rl_acct["windows"]}
        self.assertEqual(by_id["daily"]["usedPercent"], 100)
        self.assertEqual(by_id["requests"]["usedPercent"], 100)
        self.assertEqual(by_id["host-local"]["usedPercent"], 20)
        self.assertEqual(by_id["host-aslan"]["usedPercent"], 100)
        self.assertIn("429", by_id["host-aslan"]["label"])

        # Peer with disabled RPD marks requests omitted instead of counting 0
        no_rpd, _ = qw.merge_usage_payloads(
            local, [("aslan", make_payload(10.0, 50, rpd="0"))], now=now
        )
        by_id = {w["id"]: w for w in no_rpd["accounts"][0]["windows"]}
        self.assertEqual(
            by_id["requests"]["label"], "Daily requests (229 of 10000, aslan reqs n/a)"
        )
        self.assertEqual(by_id["host-aslan"]["label"], "aslan ($10.00 of $50)")

        # Local off while peer active; peer off while local active
        local_off, deg = qw.merge_usage_payloads(
            {"version": 1, "accounts": []}, [("aslan", peer)], now=now
        )
        self.assertFalse(deg)
        self.assertEqual(
            local_off["accounts"][0]["label"], "Google API ($39.02 of $50 today, local off)"
        )
        peer_off, deg = qw.merge_usage_payloads(
            local, [("aslan", {"version": 1, "accounts": []})], now=now
        )
        self.assertFalse(deg)
        self.assertEqual(
            peer_off["accounts"][0]["label"], "Google API ($9.93 of $50 today, aslan off)"
        )

        # Two peers: offline or off second peer keeps local + aslan totals, caps, and rows
        for second, note, expect_deg in (
            (None, "lenovo unavailable", True),
            ({"version": 1, "accounts": []}, "lenovo off", False),
        ):
            two_out, two_deg = qw.merge_usage_payloads(
                local, [("aslan", peer), ("lenovo", second)], now=now
            )
            self.assertIs(two_deg, expect_deg)
            two_acct = two_out["accounts"][0]
            self.assertEqual(two_acct["label"], f"Google API ($48.95 of $100 today, {note})")
            self.assertEqual(
                [w["id"] for w in two_acct["windows"]],
                ["daily", "requests", "host-local", "host-aslan"],
            )

        # Three active peers sum daily USD caps and share the lowest RPD limit
        three_out, three_deg = qw.merge_usage_payloads(
            local, [("aslan", peer), ("lenovo", make_payload(5.05, 100))], now=now
        )
        self.assertFalse(three_deg)
        three_acct = three_out["accounts"][0]
        self.assertEqual(three_acct["label"], "Google API ($54.00 of $150 today)")
        self.assertEqual(three_acct["windows"][1]["label"], "Daily requests (1021 of 10000)")
        self.assertEqual(
            [w["id"] for w in three_acct["windows"]],
            ["daily", "requests", "host-local", "host-aslan", "host-lenovo"],
        )

        # Degradation keeps honest local denominator and drops invalid/stale/already-merged peers
        yesterday = make_payload(39.02, 692, when=now - timedelta(days=1))

        def mut(base, wid=None, **kw):
            c = json.loads(json.dumps(base))
            if wid is None:
                c.update(kw)
            else:
                for w in c["accounts"][0]["windows"]:
                    if w["id"] == wid:
                        w.update(kw)
            return c

        for bad in (
            None,
            {"version": 2, "accounts": []},
            mut(peer, version=True),
            {"version": 1, "accounts": [{"id": "other", "label": "x", "windows": []}]},
            {"version": 1, "accounts": [{"id": "google-api", "label": "bad", "windows": []}]},
            mut(peer, "daily", resetsAt=[]),
            mut(peer, "requests", resetsAt={"d": reset}),
            mut(peer, "daily", usedPercent=True),
            mut(peer, "requests", usedPercent=False),
            mut(peer, "daily", usedPercent=float("nan")),
            mut(peer, "requests", usedPercent=float("inf")),
            mut(peer, "daily", usedPercent=-1),
            mut(peer, "requests", usedPercent=101),
            yesterday,
            merged,
        ):
            out, is_deg = qw.merge_usage_payloads(local, [("aslan", bad)], now=now)
            self.assertTrue(is_deg, msg=f"expected degraded for {bad!r}")
            a = out["accounts"][0]
            self.assertEqual(a["label"], "Google API ($9.93 of $50 today, aslan unavailable)")
            self.assertEqual([w["id"] for w in a["windows"]], ["daily", "requests"])
            self.assertEqual(a["windows"][0]["usedPercent"], 20)
            self.assertIn("aslan unavailable", a["windows"][0]["label"])

    def test_usage_http_server_peer_host_header_guards_and_loop(self):
        reset = qw._utc_resets_at()
        local_payload = {
            "version": 1,
            "accounts": [
                {
                    "id": "google-api",
                    "label": "Google API ($9.93 of $50 today)",
                    "providerInstanceId": "pi",
                    "windows": [
                        {
                            "id": "daily",
                            "kind": "other",
                            "label": "Daily budget",
                            "usedPercent": 20,
                            "resetsAt": reset,
                        },
                        {
                            "id": "requests",
                            "kind": "other",
                            "label": "Daily requests (229 of 10000)",
                            "usedPercent": 2,
                            "resetsAt": reset,
                        },
                    ],
                }
            ],
        }
        remote_payload = {
            "version": 1,
            "accounts": [
                {
                    "id": "google-api",
                    "label": "Google API ($39.02 of $50 today)",
                    "providerInstanceId": "pi",
                    "windows": [
                        {
                            "id": "daily",
                            "kind": "other",
                            "label": "Daily budget",
                            "usedPercent": 78,
                            "resetsAt": reset,
                        },
                        {
                            "id": "requests",
                            "kind": "other",
                            "label": "Daily requests (692 of 10000)",
                            "usedPercent": 7,
                            "resetsAt": reset,
                        },
                    ],
                }
            ],
        }
        servers = []

        def start(server):
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            servers.append((server, t))
            return server.server_address[1]

        def start_forwarder(target_port_box, *, rewrite_host=False, statuses=None):
            class ForwardHandler(BaseHTTPRequestHandler):
                def do_GET(self):
                    target = target_port_box[0]
                    conn = http.client.HTTPConnection("127.0.0.1", target, timeout=2)
                    try:
                        conn.putrequest(
                            "GET", self.path, skip_host=True, skip_accept_encoding=True
                        )
                        for key in ("Host", "Accept", "Accept-Encoding", qw.PEER_HOP_HEADER):
                            val = (
                                f"127.0.0.1:{target}"
                                if rewrite_host and key == "Host"
                                else self.headers.get(key)
                            )
                            if val is not None:
                                conn.putheader(key, val)
                        conn.endheaders()
                        resp = conn.getresponse()
                        body = resp.read()
                    finally:
                        conn.close()
                    if statuses is not None:
                        statuses.append(resp.status)
                    self.send_response(resp.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, format, *args):
                    return

            return start(ThreadingHTTPServer(("127.0.0.1", 0), ForwardHandler))

        def start_bad_peer(status, body, extra=()):
            class BadHandler(BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(status)
                    for k, v in extra:
                        self.send_header(k, v)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, format, *args):
                    return

            return start(ThreadingHTTPServer(("127.0.0.1", 0), BadHandler))

        def get_json(port, headers=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request(
                    "GET", "/usage.json", headers=headers or {"Host": f"127.0.0.1:{port}"}
                )
                resp = conn.getresponse()
                return resp.status, json.loads(resp.read().decode("utf-8"))
            finally:
                conn.close()

        try:
            remote_port = start(
                qw.make_usage_server(port=0, payload_fn=lambda: remote_payload, cache_ttl=0)
            )
            fwd_statuses = []
            fwd_port = start_forwarder([remote_port], statuses=fwd_statuses)

            # Without --peer-host, remote rejects forwarded port with 403 and local degrades
            no_host_port = start(
                qw.make_usage_server(
                    port=0,
                    payload_fn=lambda: local_payload,
                    cache_ttl=0,
                    peers=[f"aslan=http://127.0.0.1:{fwd_port}/usage.json"],
                )
            )
            st, data = get_json(no_host_port)
            self.assertEqual(st, 200)
            self.assertEqual(fwd_statuses, [403])
            self.assertEqual(
                data["accounts"][0]["label"], "Google API ($9.93 of $50 today, aslan unavailable)"
            )

            # With --peer-host, remote accepts Host header and local merges totals
            ok_port = start(
                qw.make_usage_server(
                    port=0,
                    payload_fn=lambda: local_payload,
                    cache_ttl=0,
                    peers=[
                        {
                            "label": "aslan",
                            "port": fwd_port,
                            "path": "/usage.json",
                            "host": f"127.0.0.1:{remote_port}",
                        }
                    ],
                )
            )
            st, data = get_json(ok_port)
            self.assertEqual(st, 200)
            self.assertEqual(fwd_statuses[-1], 200)
            self.assertEqual(data["accounts"][0]["label"], "Google API ($48.95 of $100 today)")

            # Non-self hop header returns local-only payload (prevents A->B->A recursion)
            st, hop_data = get_json(
                ok_port,
                headers={"Host": f"127.0.0.1:{ok_port}", qw.PEER_HOP_HEADER: "other-peer"},
            )
            self.assertEqual(st, 200)
            self.assertEqual(hop_data, local_payload)

            # Self-loop through a forwarded port gets 508 and degrades instead of deadlocking
            self_box = [0]
            loop_statuses = []
            self_fwd = start_forwarder(self_box, rewrite_host=True, statuses=loop_statuses)
            self_port = start(
                qw.make_usage_server(
                    port=0,
                    payload_fn=lambda: local_payload,
                    cache_ttl=0,
                    peers=[f"loop=http://127.0.0.1:{self_fwd}/usage.json"],
                )
            )
            self_box[0] = self_port
            st, loop_data = get_json(self_port)
            self.assertEqual(st, 200)
            self.assertEqual(loop_statuses, [508])
            self.assertEqual(
                loop_data["accounts"][0]["label"],
                "Google API ($9.93 of $50 today, loop unavailable)",
            )

            # Redirect (302) and oversized response (> 64 KiB) are rejected
            redir_port = start_bad_peer(
                302, b"", [("Location", f"http://127.0.0.1:{remote_port}/usage.json")]
            )
            big_port = start_bad_peer(200, b" " * (qw.PEER_MAX_BYTES + 10))
            for bad_port in (redir_port, big_port):
                self.assertIsNone(
                    qw.fetch_peer_usage(
                        {
                            "label": "bad",
                            "port": bad_port,
                            "path": "/usage.json",
                            "host": f"127.0.0.1:{bad_port}",
                        }
                    )
                )

            # Degraded combined response uses shorter TTL without rescanning fresh local cache
            local_calls = []
            peer_calls = []
            peer_state = [None]
            clock = [100.0]

            def count_local():
                local_calls.append(1)
                return local_payload

            def count_peer(_peer, hop_id=""):
                peer_calls.append(hop_id)
                return peer_state[0]

            ttl_port = start(
                qw.make_usage_server(
                    port=0,
                    payload_fn=count_local,
                    cache_ttl=60,
                    peers=["aslan=http://127.0.0.1:17376/usage.json"],
                    fetch_peer_fn=count_peer,
                )
            )
            with (
                patch.object(qw.time, "monotonic", side_effect=lambda: clock[0]),
                patch.object(qw, "_seconds_until_utc_midnight", return_value=3600.0),
            ):
                _, d1 = get_json(ttl_port)
                self.assertIn("aslan unavailable", d1["accounts"][0]["label"])
                clock[0] = 105.0
                get_json(ttl_port)
                self.assertEqual((len(local_calls), len(peer_calls)), (1, 1))
                peer_state[0] = remote_payload
                clock[0] = 111.0
                _, d2 = get_json(ttl_port)
                self.assertEqual(d2["accounts"][0]["label"], "Google API ($48.95 of $100 today)")
                self.assertEqual((len(local_calls), len(peer_calls)), (1, 2))

            # Malformed resetsAt list and NaN JSON degrade to HTTP 200 local usage, never 500
            bad_reset = json.loads(json.dumps(remote_payload))
            bad_reset["accounts"][0]["windows"][0]["resetsAt"] = ["bad"]
            nan_body = (
                json.dumps(remote_payload)
                .replace('"usedPercent": 78', '"usedPercent": NaN')
                .encode("utf-8")
            )
            nan_port = start_bad_peer(200, nan_body, [("Content-Type", "application/json")])
            for srv in (
                qw.make_usage_server(
                    port=0,
                    payload_fn=lambda: local_payload,
                    cache_ttl=0,
                    peers=["aslan=http://127.0.0.1:17376/usage.json"],
                    fetch_peer_fn=lambda _p, hop_id="": bad_reset,
                ),
                qw.make_usage_server(
                    port=0,
                    payload_fn=lambda: local_payload,
                    cache_ttl=0,
                    peers=[f"aslan=http://127.0.0.1:{nan_port}/usage.json"],
                ),
            ):
                st, bad_data = get_json(start(srv))
                self.assertEqual(st, 200)
                self.assertEqual(
                    bad_data["accounts"][0]["label"],
                    "Google API ($9.93 of $50 today, aslan unavailable)",
                )

            # Poll crossing 00:00 UTC discards yesterday's snapshot and reloads local usage
            d1_utc = datetime(2026, 12, 30, 23, 59, 59, 900000, tzinfo=timezone.utc)
            d2_utc = datetime(2026, 12, 31, 0, 0, 0, 200000, tzinfo=timezone.utc)
            d1_r, d2_r = "2026-12-31T00:00:00Z", "2027-01-01T00:00:00Z"
            d1_loc = json.loads(json.dumps(local_payload).replace(reset, d1_r))
            d1_rem = json.loads(json.dumps(remote_payload).replace(reset, d1_r))
            d2_loc = json.loads(
                json.dumps(local_payload).replace(reset, d2_r).replace("$9.93", "$0.00")
            )
            d2_rem = json.loads(
                json.dumps(remote_payload).replace(reset, d2_r).replace("$39.02", "$1.00")
            )
            u_clk, m_clk, r_loc, r_peer = [d1_utc], [1000.0], [], [0]

            def roll_loc():
                r_loc.append(u_clk[0])
                return d1_loc if u_clk[0].day == 30 else d2_loc

            def roll_peer(_p, hop_id=""):
                r_peer[0] += 1
                if r_peer[0] == 1:
                    u_clk[0], m_clk[0] = d2_utc, 1000.3
                    return d1_rem
                return d2_rem

            roll_port = start(
                qw.make_usage_server(
                    port=0,
                    payload_fn=roll_loc,
                    cache_ttl=60,
                    peers=["aslan=http://127.0.0.1:17376/usage.json"],
                    fetch_peer_fn=roll_peer,
                )
            )
            with (
                patch.object(qw, "_utc_now", side_effect=lambda now=None: now or u_clk[0]),
                patch.object(qw.time, "monotonic", side_effect=lambda: m_clk[0]),
            ):
                st, r1 = get_json(roll_port)
                self.assertEqual(
                    (st, r1["accounts"][0]["label"], len(r_loc)),
                    (200, "Google API ($0.00 of $50 today, aslan unavailable)", 2),
                )
                u_clk[0], m_clk[0] = d2_utc + timedelta(seconds=40), 1040.3
                st, r2 = get_json(roll_port)
                self.assertEqual(
                    (st, r2["accounts"][0]["label"], len(r_loc)),
                    (200, "Google API ($1.00 of $100 today)", 2),
                )
            self.assertTrue(qw.merge_usage_payloads(d1_loc, [("aslan", d1_rem)], now=d2_utc)[1])

            # Original short invalid-port error stays unchanged without --peer
            with patch.object(qw.sys, "argv", ["quota-watch", "--serve", "--port", "bad"]):
                with self.assertRaises(SystemExit) as ctx:
                    qw.main()
            self.assertEqual(str(ctx.exception), "invalid port: bad")

            # Two live peers: HTTP 500 or timeout on second peer keeps local + first peer
            release_slow = threading.Event()
            try:
                err500_port = start_bad_peer(500, b"boom")

                class SlowHandler(BaseHTTPRequestHandler):
                    def do_GET(self):
                        release_slow.wait(timeout=2)
                        try:
                            self.send_response(200)
                            self.send_header("Content-Length", "2")
                            self.end_headers()
                            self.wfile.write(b"{}")
                        except OSError:
                            pass

                    def log_message(self, format, *args):
                        return

                slow_port = start(ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler))
                for bad_p in (err500_port, slow_port):
                    two_port = start(
                        qw.make_usage_server(
                            port=0,
                            payload_fn=lambda: local_payload,
                            cache_ttl=0,
                            peers=[
                                {
                                    "label": "aslan",
                                    "port": fwd_port,
                                    "path": "/usage.json",
                                    "host": f"127.0.0.1:{remote_port}",
                                },
                                {
                                    "label": "lenovo",
                                    "port": bad_p,
                                    "path": "/usage.json",
                                    "host": "127.0.0.1:17374",
                                },
                            ],
                            fetch_peer_fn=lambda peer, hop_id="": qw.fetch_peer_usage(
                                peer, timeout=0.15, hop_id=hop_id
                            ),
                        )
                    )
                    st, two_data = get_json(two_port)
                    self.assertEqual(st, 200)
                    two_acct = two_data["accounts"][0]
                    self.assertEqual(
                        two_acct["label"],
                        "Google API ($48.95 of $100 today, lenovo unavailable)",
                    )
                    self.assertEqual(
                        [w["id"] for w in two_acct["windows"]],
                        ["daily", "requests", "host-local", "host-aslan"],
                    )
            finally:
                release_slow.set()
        finally:
            for srv, thread in servers:
                srv.shutdown()
                srv.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
