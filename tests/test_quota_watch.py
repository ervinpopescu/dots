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

    def _google_env_and_patch(self):
        env = {
            "GEMINI_API_KEY": "secret-key-value",
            "GOOGLE_DAILY_USD": "50",
            "GOOGLE_RPD": "100",
        }
        usage = {
            "reqs": 25,
            "spent": 12.27,
            "recent_429": False,
            "cache_read": 0,
            "prompt_tokens": 0,
        }
        return env, patch.object(qw, "scan_google_usage", return_value=usage)

    def _expected_google_account(self):
        return {
            "id": "google-api",
            "label": "Google API ($12.27 of $50 today)",
            "providerInstanceId": "pi",
            "windows": [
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
        }

    def _write_extra_provider(self, td, data, *, cfg_overrides=None, mtime=None):
        root = Path(td)
        mon_path = root / "monitor.json"
        raw = data if isinstance(data, str) else json.dumps(data)
        mon_path.write_text(raw, encoding="utf-8")
        if mtime is not None:
            os.utime(mon_path, (mtime, mtime))
        cfg = {
            "file": str(mon_path),
            "key": "quota.second",
            "id": "second-provider",
            "label": "Second Provider",
            "providerInstanceId": "second-provider",
        }
        if cfg_overrides:
            cfg.update(cfg_overrides)
        cfg_path = root / "extra-provider.json"
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        return mon_path, cfg_path

    def test_extra_provider_normal_data_and_google_unchanged(self):
        now = datetime(2026, 12, 27, 15, 30, 0, tzinfo=timezone.utc)
        future_reset = "2026-12-27T20:00:00Z"
        monitor = {
            "quota": {
                "second": {
                    "status": "ok",
                    "stale": False,
                    "ageMinutes": 12.5,
                    "observedAt": "2026-12-27T15:17:30Z",
                    "buckets": {
                        "pool-a": {
                            "pct": 65.0,
                            "model": "model-a",
                            "lowOrExhausted": False,
                        },
                        "pool_b": {
                            "pct": 10.0,
                            "model": "model-b",
                            "resetAt": "2026-12-27T19:00:00+00:00",
                            "lowOrExhausted": True,
                        },
                        f"shared-reset:{future_reset}": {
                            "pct": 0.0,
                            "model": None,
                            "resetAt": future_reset,
                            "lowOrExhausted": True,
                        },
                    },
                    "lowOrExhausted": [],
                }
            }
        }
        with tempfile.TemporaryDirectory() as td:
            _, cfg_path = self._write_extra_provider(td, monitor, mtime=now.timestamp())
            env, scan_patch = self._google_env_and_patch()
            env["QUOTA_WATCH_EXTRA_CONFIG"] = str(cfg_path)
            with scan_patch:
                payload = qw.google_usage_payload(env=env, now=now)

        self.assertEqual(payload["version"], 1)
        self.assertEqual(len(payload["accounts"]), 2)
        self.assertEqual(payload["accounts"][0], self._expected_google_account())

        second = payload["accounts"][1]
        self.assertEqual(second["id"], "second-provider")
        self.assertEqual(second["label"], "Second Provider")
        self.assertEqual(second["providerInstanceId"], "second-provider")
        self.assertEqual(
            second["windows"],
            [
                {
                    "id": "pool-a",
                    "kind": "other",
                    "label": "Pool A (model-a)",
                    "usedPercent": 35,
                },
                {
                    "id": "pool_b",
                    "kind": "other",
                    "label": "Pool B (model-b, low)",
                    "usedPercent": 90,
                    "resetsAt": "2026-12-27T19:00:00Z",
                },
                {
                    "id": f"shared-reset:{future_reset}",
                    "kind": "other",
                    "label": "Shared reset (low)",
                    "usedPercent": 100,
                    "resetsAt": future_reset,
                },
            ],
        )

    def test_extra_provider_reads_default_home_and_xdg_config_and_data_metadata(self):
        now = datetime(2026, 12, 27, 15, 30, 0, tzinfo=timezone.utc)
        monitor = {
            "quota": {
                "second": {
                    "id": "from-data",
                    "label": "From Data",
                    "providerInstanceId": "from-data-instance",
                    "status": "ok",
                    "stale": False,
                    "ageMinutes": 2,
                    "buckets": {"pool-a": {"pct": 40, "model": "model-a"}},
                }
            }
        }
        with tempfile.TemporaryDirectory() as td:
            mon_path = Path(td) / "monitor.json"
            mon_path.write_text(json.dumps(monitor), encoding="utf-8")
            os.utime(mon_path, (now.timestamp(), now.timestamp()))
            cfg_dir = Path(td) / ".config" / "quota-watch"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "extra-provider.json").write_text(
                json.dumps({"file": str(mon_path), "key": "quota.second"}),
                encoding="utf-8",
            )
            with patch.object(qw, "has_google_key", return_value=False):
                by_home = qw.google_usage_payload(env={"HOME": td}, now=now)
                by_xdg = qw.google_usage_payload(
                    env={"XDG_CONFIG_HOME": str(Path(td) / ".config")}, now=now
                )
        for payload in (by_home, by_xdg):
            self.assertEqual(len(payload["accounts"]), 1)
            acct = payload["accounts"][0]
            self.assertEqual(acct["id"], "from-data")
            self.assertEqual(acct["label"], "From Data")
            self.assertEqual(acct["providerInstanceId"], "from-data-instance")
            self.assertEqual(acct["windows"][0]["usedPercent"], 60)

    def test_extra_provider_missing_config_or_file_leaves_google_only(self):
        now = datetime(2026, 12, 27, 15, 30, 0, tzinfo=timezone.utc)
        for extra in (
            {},
            {"QUOTA_WATCH_EXTRA_CONFIG": ""},
            {"QUOTA_WATCH_EXTRA_CONFIG": "/nonexistent/extra-provider.json"},
        ):
            env, scan_patch = self._google_env_and_patch()
            env.update(extra)
            with scan_patch:
                payload = qw.google_usage_payload(env=env, now=now)
            self.assertEqual(
                payload, {"version": 1, "accounts": [self._expected_google_account()]}
            )

        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "extra-provider.json"
            cfg_path.write_text(
                json.dumps({"file": "/nonexistent/monitor.json", "id": "second-provider"}),
                encoding="utf-8",
            )
            env, scan_patch = self._google_env_and_patch()
            env["QUOTA_WATCH_EXTRA_CONFIG"] = str(cfg_path)
            with scan_patch:
                payload = qw.google_usage_payload(env=env, now=now)
            self.assertEqual(
                payload, {"version": 1, "accounts": [self._expected_google_account()]}
            )

    def test_extra_provider_bad_json_or_malformed_data_never_fails(self):
        now = datetime(2026, 12, 27, 15, 30, 0, tzinfo=timezone.utc)
        bad_payloads = [
            "{not-json",
            "[]",
            json.dumps({"quota": []}),
            json.dumps({"quota": {"second": "bad"}}),
            json.dumps(
                {"quota": {"second": {"status": "unavailable", "buckets": {"a": {"pct": 50}}}}}
            ),
            json.dumps(
                {"quota": {"second": {"status": "ok", "buckets": {"a": {"pct": float("nan")}}}}}
            ),
            json.dumps({"quota": {"second": {"status": "ok", "buckets": {"a": {"pct": None}}}}}),
            json.dumps({"quota": {"second": {"status": "ok", "buckets": {"a": {"pct": True}}}}}),
        ]
        with tempfile.TemporaryDirectory() as td:
            for raw in bad_payloads:
                _, cfg_path = self._write_extra_provider(td, raw, mtime=now.timestamp())
                env, scan_patch = self._google_env_and_patch()
                env["QUOTA_WATCH_EXTRA_CONFIG"] = str(cfg_path)
                with scan_patch:
                    payload = qw.google_usage_payload(env=env, now=now)
                self.assertEqual(
                    payload,
                    {"version": 1, "accounts": [self._expected_google_account()]},
                    msg=f"raw={raw!r}",
                )

    def test_extra_provider_skips_blank_and_whitespace_bucket_names(self):
        now = datetime(2026, 12, 27, 15, 30, 0, tzinfo=timezone.utc)
        monitor = {
            "quota": {
                "second": {
                    "status": "ok",
                    "stale": False,
                    "ageMinutes": 5,
                    "buckets": {
                        "": {"pct": 50, "model": "model-x"},
                        "   ": {"pct": 50, "model": "model-y"},
                        "\t\n": {"pct": 50, "model": "model-z"},
                        "pool-a": {"pct": 40, "model": "model-a"},
                        " pool-a ": {"pct": 10, "model": "model-dup"},
                    },
                }
            }
        }
        with tempfile.TemporaryDirectory() as td:
            _, cfg_path = self._write_extra_provider(td, monitor, mtime=now.timestamp())
            env, scan_patch = self._google_env_and_patch()
            env["QUOTA_WATCH_EXTRA_CONFIG"] = str(cfg_path)
            with scan_patch:
                payload = qw.google_usage_payload(env=env, now=now)
            self.assertEqual(len(payload["accounts"]), 2)
            self.assertEqual([w["id"] for w in payload["accounts"][1]["windows"]], ["pool-a"])

            # Only blank bucket names -> omit second account, keep Google account
            monitor["quota"]["second"]["buckets"] = {"": {"pct": 50}, "   ": {"pct": 25}}
            _, cfg_path = self._write_extra_provider(td, monitor, mtime=now.timestamp())
            with scan_patch:
                only_google = qw.google_usage_payload(env=env, now=now)
            self.assertEqual(
                only_google, {"version": 1, "accounts": [self._expected_google_account()]}
            )

    def test_extra_provider_stale_flag_old_age_and_old_file_mtime(self):
        now = datetime(2026, 12, 27, 15, 30, 0, tzinfo=timezone.utc)
        cases = [
            (
                {
                    "status": "ok",
                    "stale": True,
                    "ageMinutes": 45,
                    "observedAt": "2026-12-27T14:45:00Z",
                    "buckets": {"pool-a": {"pct": 80, "model": "model-a"}},
                },
                now.timestamp(),
                "Second Provider (stale, 45m old)",
            ),
            (
                {
                    "status": "ok",
                    "stale": False,
                    "ageMinutes": 245,
                    "observedAt": "2026-12-27T11:25:00Z",
                    "buckets": {"pool-a": {"pct": 80, "model": "model-a"}},
                },
                now.timestamp(),
                "Second Provider (stale, 4h 5m old)",
            ),
            (
                {
                    "status": "ok",
                    "stale": False,
                    "ageMinutes": 10,
                    "observedAt": "2026-12-27T11:30:00Z",
                    "buckets": {"pool-a": {"pct": 80, "model": "model-a"}},
                },
                now.timestamp(),
                "Second Provider (stale, 4h old)",
            ),
            (
                {
                    "status": "ok",
                    "stale": False,
                    "ageMinutes": 5,
                    "buckets": {"pool-a": {"pct": 80, "model": "model-a"}},
                },
                (now - timedelta(hours=5)).timestamp(),
                "Second Provider (stale, 5h old)",
            ),
        ]
        with tempfile.TemporaryDirectory() as td:
            for entry, mtime, expected_label in cases:
                _, cfg_path = self._write_extra_provider(
                    td, {"quota": {"second": entry}}, mtime=mtime
                )
                env, scan_patch = self._google_env_and_patch()
                env["QUOTA_WATCH_EXTRA_CONFIG"] = str(cfg_path)
                with scan_patch:
                    payload = qw.google_usage_payload(env=env, now=now)
                self.assertEqual(len(payload["accounts"]), 2)
                self.assertEqual(payload["accounts"][0], self._expected_google_account())
                self.assertEqual(payload["accounts"][1]["label"], expected_label)

    def test_extra_provider_skips_expired_shared_reset_windows(self):
        now = datetime(2026, 12, 27, 15, 30, 0, tzinfo=timezone.utc)
        past_reset = "2026-12-27T14:00:00Z"
        future_reset = "2026-12-27T18:00:00Z"
        monitor = {
            "quota": {
                "second": {
                    "status": "ok",
                    "stale": False,
                    "ageMinutes": 5,
                    "buckets": {
                        f"shared-reset:{past_reset}": {
                            "pct": 0,
                            "resetAt": past_reset,
                            "lowOrExhausted": True,
                        },
                        "shared-reset:2026-12-27T15:00:00Z": {
                            "pct": 0,
                            "lowOrExhausted": True,
                        },
                        f"shared-reset:{future_reset}": {
                            "pct": 5,
                            "resetAt": future_reset,
                            "lowOrExhausted": True,
                        },
                    },
                }
            }
        }
        with tempfile.TemporaryDirectory() as td:
            _, cfg_path = self._write_extra_provider(td, monitor, mtime=now.timestamp())
            env, scan_patch = self._google_env_and_patch()
            env["QUOTA_WATCH_EXTRA_CONFIG"] = str(cfg_path)
            with scan_patch:
                payload = qw.google_usage_payload(env=env, now=now)
            self.assertEqual(
                [w["id"] for w in payload["accounts"][1]["windows"]],
                [f"shared-reset:{future_reset}"],
            )

            # All buckets expired -> omit second account, keep Google account
            monitor["quota"]["second"]["buckets"] = {
                f"shared-reset:{past_reset}": {"pct": 0, "resetAt": past_reset}
            }
            self._write_extra_provider(td, monitor, mtime=now.timestamp())
            with scan_patch:
                only_google = qw.google_usage_payload(env=env, now=now)
            self.assertEqual(
                only_google, {"version": 1, "accounts": [self._expected_google_account()]}
            )

    def test_extra_provider_bounds_file_buckets_and_response_size(self):
        now = datetime(2026, 12, 27, 15, 30, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as td:
            # 1) Input file larger than 1 MiB -> omit second account, keep Google account
            huge_file = json.dumps(
                {
                    "quota": {
                        "second": {
                            "status": "ok",
                            "buckets": {"pool-a": {"pct": 50, "model": "m" * (1024 * 1024 + 10)}},
                        }
                    }
                }
            )
            _, cfg_path = self._write_extra_provider(td, huge_file, mtime=now.timestamp())
            env, scan_patch = self._google_env_and_patch()
            env["QUOTA_WATCH_EXTRA_CONFIG"] = str(cfg_path)
            with scan_patch:
                payload = qw.google_usage_payload(env=env, now=now)
            self.assertEqual(
                payload, {"version": 1, "accounts": [self._expected_google_account()]}
            )

            # 2) More than MAX_EXTRA_BUCKETS buckets -> capped deterministically
            many_buckets = {
                f"pool-{i:03d}": {"pct": 50} for i in range(qw.MAX_EXTRA_BUCKETS + 20)
            }
            self._write_extra_provider(
                td,
                {"quota": {"second": {"status": "ok", "buckets": many_buckets}}},
                mtime=now.timestamp(),
            )
            with scan_patch:
                capped = qw.google_usage_payload(env=env, now=now)
            self.assertEqual(len(capped["accounts"][1]["windows"]), qw.MAX_EXTRA_BUCKETS)

            # 3) Input file <= 1 MiB but combined JSON response > 1 MiB -> omit second account
            padding = "x" * (qw.MAX_EXTRA_FILE_BYTES - 500)
            self._write_extra_provider(
                td,
                {
                    "quota": {
                        "second": {
                            "status": "ok",
                            "buckets": {"pool-a": {"pct": 50, "model": padding}},
                        }
                    }
                },
                mtime=now.timestamp(),
            )
            with scan_patch:
                oversized = qw.google_usage_payload(env=env, now=now)
            self.assertEqual(
                oversized, {"version": 1, "accounts": [self._expected_google_account()]}
            )
            self.assertLessEqual(
                len(json.dumps(oversized, separators=(",", ":")).encode("utf-8")),
                qw.MAX_USAGE_RESPONSE_BYTES,
            )

    def test_extra_provider_omits_invalid_provider_instance_id(self):
        now = datetime(2026, 12, 27, 15, 30, 0, tzinfo=timezone.utc)
        invalid_ids = [
            "has space",
            "has.period",
            "1leading-digit",
            "a" * 65,
            "valid-id\n",
        ]
        valid_64 = "a" * 64
        base_entry = {
            "status": "ok",
            "stale": False,
            "ageMinutes": 2,
            "buckets": {"pool-a": {"pct": 50, "model": "model-a"}},
        }
        with tempfile.TemporaryDirectory() as td:
            env, scan_patch = self._google_env_and_patch()
            for bad in invalid_ids:
                # Invalid in config
                _, cfg_path = self._write_extra_provider(
                    td,
                    {"quota": {"second": base_entry}},
                    cfg_overrides={"providerInstanceId": bad},
                    mtime=now.timestamp(),
                )
                env["QUOTA_WATCH_EXTRA_CONFIG"] = str(cfg_path)
                with scan_patch:
                    payload = qw.google_usage_payload(env=env, now=now)
                self.assertEqual(len(payload["accounts"]), 2, msg=f"cfg bad={bad!r}")
                self.assertNotIn("providerInstanceId", payload["accounts"][1], msg=f"cfg={bad!r}")

                # Invalid in data file (config omits providerInstanceId)
                entry_with_bad = dict(base_entry, providerInstanceId=bad)
                _, cfg_path = self._write_extra_provider(
                    td,
                    {"quota": {"second": entry_with_bad}},
                    cfg_overrides={"providerInstanceId": None},
                    mtime=now.timestamp(),
                )
                env["QUOTA_WATCH_EXTRA_CONFIG"] = str(cfg_path)
                with scan_patch:
                    payload = qw.google_usage_payload(env=env, now=now)
                self.assertEqual(len(payload["accounts"]), 2, msg=f"data bad={bad!r}")
                self.assertNotIn(
                    "providerInstanceId", payload["accounts"][1], msg=f"data={bad!r}"
                )

            # Fallback to invalid account id omits providerInstanceId
            _, cfg_path = self._write_extra_provider(
                td,
                {"quota": {"second": base_entry}},
                cfg_overrides={"id": "1invalid", "providerInstanceId": None},
                mtime=now.timestamp(),
            )
            env["QUOTA_WATCH_EXTRA_CONFIG"] = str(cfg_path)
            with scan_patch:
                payload = qw.google_usage_payload(env=env, now=now)
            self.assertEqual(payload["accounts"][1]["id"], "1invalid")
            self.assertNotIn("providerInstanceId", payload["accounts"][1])

            # Exactly 64 valid characters is kept
            _, cfg_path = self._write_extra_provider(
                td,
                {"quota": {"second": base_entry}},
                cfg_overrides={"providerInstanceId": valid_64},
                mtime=now.timestamp(),
            )
            env["QUOTA_WATCH_EXTRA_CONFIG"] = str(cfg_path)
            with scan_patch:
                payload = qw.google_usage_payload(env=env, now=now)
            self.assertEqual(payload["accounts"][1]["providerInstanceId"], valid_64)

    def test_extra_provider_trims_ufeff_like_javascript(self):
        now = datetime(2026, 12, 27, 15, 30, 0, tzinfo=timezone.utc)
        monitor = {
            "quota": {
                "second": {
                    "status": "ok",
                    "stale": False,
                    "ageMinutes": 2,
                    "buckets": {
                        "\ufeff": {"pct": 50, "model": "ignored"},
                        " \ufeff\t ": {"pct": 50, "model": "ignored"},
                        "\ufeffpool-a\ufeff": {"pct": 40, "model": "\ufeff"},
                    },
                }
            }
        }
        with tempfile.TemporaryDirectory() as td:
            env, scan_patch = self._google_env_and_patch()
            # Account label containing only U+FEFF falls back to account id
            _, cfg_path = self._write_extra_provider(
                td,
                monitor,
                cfg_overrides={"label": "\ufeff"},
                mtime=now.timestamp(),
            )
            env["QUOTA_WATCH_EXTRA_CONFIG"] = str(cfg_path)
            with scan_patch:
                payload = qw.google_usage_payload(env=env, now=now)
            self.assertEqual(len(payload["accounts"]), 2)
            second = payload["accounts"][1]
            self.assertEqual(second["label"], "second-provider")
            self.assertEqual(
                second["windows"],
                [{"id": "pool-a", "kind": "other", "label": "Pool A", "usedPercent": 60}],
            )

            # Only U+FEFF bucket name -> omit second account, keep Google
            monitor["quota"]["second"]["buckets"] = {"\ufeff": {"pct": 50}}
            self._write_extra_provider(td, monitor, mtime=now.timestamp())
            with scan_patch:
                only_google = qw.google_usage_payload(env=env, now=now)
            self.assertEqual(
                only_google, {"version": 1, "accounts": [self._expected_google_account()]}
            )

            # Account id and label only U+FEFF -> omit second account, keep Google
            monitor["quota"]["second"]["buckets"] = {"pool-a": {"pct": 50}}
            self._write_extra_provider(
                td,
                monitor,
                cfg_overrides={"id": "\ufeff", "label": "\ufeff"},
                mtime=now.timestamp(),
            )
            with scan_patch:
                only_google_acct = qw.google_usage_payload(env=env, now=now)
            self.assertEqual(
                only_google_acct, {"version": 1, "accounts": [self._expected_google_account()]}
            )


if __name__ == "__main__":
    unittest.main()
