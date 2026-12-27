"""Behavior tests for the cptn_fleet package and its bin/ starters."""

from __future__ import annotations

import json
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "bin"))

from cptn_fleet import config as cfg_mod  # noqa: E402
from cptn_fleet import inbox as inbox_mod  # noqa: E402
from cptn_fleet import monitor as mon_mod  # noqa: E402
from cptn_fleet import pools as pools_mod  # noqa: E402
from cptn_fleet import render as ren_mod  # noqa: E402
from cptn_fleet import routing as route_mod  # noqa: E402
from cptn_fleet import scan as scan_mod  # noqa: E402

MONITOR_BIN = REPO_ROOT / "bin" / "executable_fleet-monitor.py"
RENDER_BIN = REPO_ROOT / "bin" / "executable_render-status.py"
NOW = datetime(2026, 12, 27, 12, 0, 0, tzinfo=UTC)
NOW_ISO = "2026-12-27T12:00:00Z"


def _make_db(
    path: pathlib.Path,
    *,
    threads: list[tuple] = (),
    runs: list[tuple] = (),
    items: list[tuple] = (),
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.executescript(
        """
        CREATE TABLE orchestration_v2_projection_threads (
            thread_id TEXT PRIMARY KEY, title TEXT, provider_instance_id TEXT,
            default_provider TEXT, created_at TEXT, updated_at TEXT,
            archived_at TEXT, deleted_at TEXT
        );
        CREATE TABLE orchestration_v2_projection_runs (
            run_id TEXT PRIMARY KEY, thread_id TEXT, ordinal INTEGER, provider TEXT,
            provider_instance_id TEXT, status TEXT, completed_at TEXT, payload_json TEXT
        );
        CREATE TABLE orchestration_v2_projection_turn_items (
            item_id TEXT PRIMARY KEY, thread_id TEXT, run_id TEXT, ordinal INTEGER,
            type TEXT, status TEXT, payload_json TEXT
        );
        """
    )
    con.executemany(
        "INSERT INTO orchestration_v2_projection_threads VALUES (?,?,?,?,?,?,NULL,NULL)", threads
    )
    con.executemany("INSERT INTO orchestration_v2_projection_runs VALUES (?,?,?,?,?,?,?,?)", runs)
    con.executemany(
        "INSERT INTO orchestration_v2_projection_turn_items VALUES (?,?,?,?,?,?,?)", items
    )
    con.commit()
    con.close()


def _base_quota(*, measured_at: str = NOW_ISO) -> dict:
    return {
        "exitCode": 0,
        "measuredAt": measured_at,
        "claude": {
            "stale": False,
            "error": None,
            "exitCode": 0,
            "measuredAt": measured_at,
            "windows": {"five_hour": 50, "seven_day": 60},
            "minutesToReset": {"five_hour": 120, "seven_day": 1440},
        },
        "codex": {
            "stale": False,
            "error": None,
            "exitCode": 0,
            "measuredAt": measured_at,
            "windows": {"five_hour": 50, "weekly": 60},
            "minutesToReset": {"five_hour": 120, "weekly": 1440},
        },
        "agy": {
            "stale": False,
            "error": None,
            "exitCode": 0,
            "measuredAt": measured_at,
            "windows": {
                "gemini_5h": 50,
                "gemini_weekly": 60,
                "claude_gpt_5h": 50,
                "claude_gpt_weekly": 60,
            },
            "minutesToReset": {
                "gemini_5h": 120,
                "gemini_weekly": 1440,
                "claude_gpt_5h": 120,
                "claude_gpt_weekly": 1440,
            },
        },
        "google": {
            "stale": False,
            "key_ok": True,
            "pct": 80,
            "budget_pct": 80,
            "reqs": 10,
            "spent_usd": 20.0,
            "day_usd": 100.0,
            "spent_by_host": {"local": 10.0, "remote": 10.0},
            "spend_complete": True,
            "cache_pct": 80.0,
            "recent_429": False,
            "unscoped_429": False,
            "model_cooldowns": {},
            "models": {
                "gemini-4-neon": {"healthy": True, "blocked": False, "pct": 80},
                "gemini-helium": {"healthy": True, "blocked": False, "pct": 80},
            },
            "healthy_models": ["gemini-4-neon", "gemini-helium"],
            "measuredAt": measured_at,
        },
    }


def _nested_429(quota_id: str, model: str, retry_delay: str, desc: str) -> str:
    inner = {
        "error": {
            "message": f"Quota exceeded. {desc}",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [
                        {
                            "quotaId": quota_id,
                            "quotaValue": "100",
                            "quotaDimensions": {"model": model},
                            "description": desc,
                        }
                    ],
                },
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": retry_delay},
            ],
        }
    }
    return json.dumps({"error": {"code": 429, "message": json.dumps(inner)}})


def _write_pi_session(path: pathlib.Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


def _pi_msg(ts: str, model: str, *, cost: float = 0.0, stop: str = "stop", err: str = "") -> dict:
    return {
        "type": "message",
        "timestamp": ts,
        "message": {
            "role": "assistant",
            "provider": "google",
            "model": model,
            "stopReason": stop,
            "errorMessage": err,
            "usage": {
                "input": 100,
                "output": 20,
                "cacheRead": 80,
                "cacheWrite": 0,
                "cost": {"total": cost},
            },
        },
    }


def _cfg(tmp_path: pathlib.Path, **overrides) -> cfg_mod.Config:
    base = {
        "hosts": (cfg_mod.Host("local"),),
        "inbox_host": "local",
        "inbox_env_id": "env1",
        "inbox_providers": ("inbox-bot",),
        "inbox_prefixes": ("💬", "TASK:"),
        "inbox_state_path": tmp_path / "inbox-state.json",
        "state_dir": tmp_path / "state",
        "exclude_thread_ids": (),
        "google_sessions_dir": tmp_path / "sessions",
        "google_auth_path": tmp_path / "auth.json",
        "limits": cfg_mod.Limits(),
        "queue_path": None,
        "output_md_path": tmp_path / "state" / "fleet-status.md",
        "cache_path": tmp_path / "state" / "fleet-monitor-last.json",
        "timezone": "UTC",
        "repo_owner": "octo",
        "tracked_items": (),
        "extra_links": (),
    }
    base.update(overrides)
    return cfg_mod.Config(**base)


@pytest.mark.parametrize(
    ("spec", "expected_name", "expected_type", "expected_target"),
    [
        ("local=local", "local", "local", ""),
        ("box=ssh://user@example.invalid", "box", "ssh", "user@example.invalid"),
    ],
)
def test_parse_host_spec_valid(spec, expected_name, expected_type, expected_target):
    host = cfg_mod.parse_host_spec(spec)
    assert (host.name, host.type, host.target) == (expected_name, expected_type, expected_target)


@pytest.mark.parametrize(
    "bad", ["no-equals", "=local", "a=ftp://x", "a=ssh://-oProxyCommand=bad"]
)
def test_parse_host_spec_rejects_invalid(bad):
    with pytest.raises(ValueError):
        cfg_mod.parse_host_spec(bad)


def test_load_config_from_env_path_and_atomic_write(tmp_path, monkeypatch):
    cfg_file = tmp_path / "cfg.json"
    cfg_file.write_text(
        json.dumps(
            {"stateDir": str(tmp_path / "s"), "googleDailyUsd": 50, "googleHostStartUsd": 20}
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("CPTN_FLEET_CONFIG", str(cfg_file))
    cfg = cfg_mod.load_config()
    assert cfg.limits.google_daily_usd == 50.0
    assert (cfg.limits.google_start_usd, cfg.limits.google_stop_usd) == (44.0, 47.5)
    assert cfg.limits.google_host_start_usd == 20.0

    target = tmp_path / "atomic.txt"
    cfg_mod.atomic_write_text(target, "first")
    with mock.patch("cptn_fleet.config.os.replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            cfg_mod.atomic_write_text(target, "second")
    assert target.read_text(encoding="utf-8") == "first"

    bad = tmp_path / "bad.json"
    bad.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError):
        cfg_mod.load_config(bad)


@pytest.mark.parametrize(
    ("pool", "five_h", "weekly", "min_5h", "exp_healthy", "exp_continue", "exp_expiring"),
    [
        ("claude", 50, 60, 120, True, True, False),
        ("claude", 50, 60, 70, True, True, True),
        ("claude", 12, 60, 120, False, True, False),
        ("claude", 10, 60, 120, False, False, False),
        ("claude", 5, 60, 20, True, True, True),
        ("claude", 3, 60, 20, False, True, False),
        ("codex", 14, 60, 120, False, True, False),
        ("codex", 15, 20, 120, False, False, False),
        ("agy_gemini", 21, 21, 60, True, True, False),
        ("agy_gemini", 25, 25, 60, True, True, True),
        ("agy_gemini", 20, 50, 60, False, False, False),
        ("agy_claude", 11, 3, 60, True, True, True),
        ("agy_claude", 10, 50, 60, False, False, False),
        ("agy_claude", 50, 2, 60, False, False, False),
    ],
)
def test_window_pool_limits(
    pool, five_h, weekly, min_5h, exp_healthy, exp_continue, exp_expiring
):
    q = _base_quota()
    spec = pools_mod.POOL_SPECS[pool]
    q[spec.source]["windows"][spec.five_hour_key] = five_h
    q[spec.source]["windows"][spec.weekly_key] = weekly
    q[spec.source]["minutesToReset"][spec.five_hour_key] = min_5h
    res = pools_mod.evaluate_pools(q, now=NOW)[pool]
    assert (res["healthy"], res["continue_ok"], res["expiring_5h"]) == (
        exp_healthy,
        exp_continue,
        exp_expiring,
    )


@pytest.mark.parametrize(
    ("patch", "expected_usable"),
    [
        ({"measuredAt": "2026-12-27T11:00:00Z"}, False),
        ({"stale": True}, False),
        ({"error": "rate limit"}, False),
        ({"exitCode": 2}, False),
        ({"windows": {"five_hour": float("nan")}}, False),
    ],
)
def test_unusable_quota_closes_pool(patch, expected_usable):
    q = _base_quota()
    q["claude"].update(patch)
    res = pools_mod.evaluate_pools(q, now=NOW)["claude"]
    assert res["usable"] is expected_usable
    assert res["healthy"] is False
    assert res["continue_ok"] is False


def test_google_zero_budget_and_incomplete_spend_close_start():
    q = _base_quota()
    zero = pools_mod.evaluate_pools(q, limits=cfg_mod.Limits(google_daily_usd=0.0), now=NOW)[
        "google"
    ]
    assert (zero["budget_pct"], zero["healthy"], zero["continue_ok"]) == (0, False, False)

    q["google"]["spend_complete"] = False
    q["google"]["spent_by_host"] = {"local": 10.0, "remote": None}
    inc = pools_mod.evaluate_pools(q, now=NOW)["google"]
    assert (inc["healthy"], inc["continue_ok"]) == (False, True)


@pytest.mark.parametrize(
    ("task_class", "host", "expected_first", "expected_instance"),
    [
        ("review", cfg_mod.Host("local", "local"), "gpt-6.2-sol", "codex"),
        ("hard_code", cfg_mod.Host("local", "local"), "antigravity/gemini-4-neon", "pi"),
        ("easy_code", cfg_mod.Host("local", "local"), "antigravity/gemini-helium", "pi"),
        ("audit", cfg_mod.Host("local", "local"), "google/gemini-4-neon", "pi"),
        ("hard_code", cfg_mod.Host("rem", "ssh", "u@h"), "antigravity/gemini-4-neon", "pi"),
    ],
)
def test_routing_table_selects_expected_first_candidate(
    task_class, host, expected_first, expected_instance
):
    pools = pools_mod.evaluate_pools(_base_quota(), now=NOW)
    routing = route_mod.build_routing(pools, hosts=(host,), limits=cfg_mod.Limits())
    first = routing[host.name][task_class][0]
    assert (first["model"], first["instanceId"]) == (expected_first, expected_instance)


def test_routing_host_flags_and_expiring_priority_and_host_spend_cap():
    q = _base_quota()
    q["claude"]["minutesToReset"]["five_hour"] = 60
    q["google"]["spent_by_host"] = {"local": 41.0, "remote": 5.0}
    pools = pools_mod.evaluate_pools(q, now=NOW)
    local_h = cfg_mod.Host("local", "local")
    rem_h = cfg_mod.Host("remote", "ssh", "u@h")
    routing = route_mod.build_routing(pools, hosts=(local_h, rem_h), limits=cfg_mod.Limits())
    assert routing["local"]["easy_code"][0]["instanceId"] == "pi"
    assert all(c["pool"] != "google" for c in routing["local"]["review"])
    assert any(c["pool"] == "google" for c in routing["remote"]["review"])
    agy_local = next(c for c in routing["local"]["hard_code"] if c["pool"] == "agy_claude")
    agy_remote = next(c for c in routing["remote"]["hard_code"] if c["pool"] == "agy_claude")
    agy_easy = next(c for c in routing["local"]["easy_code"] if c["pool"] == "agy_claude")
    assert (agy_local["instanceId"], agy_local["model"]) == ("antigravity", "claude-sonnet-5-5")
    assert (agy_remote["instanceId"], agy_remote["model"]) == (
        "pi",
        "antigravity/claude-sonnet-5-5",
    )
    assert (agy_easy["instanceId"], agy_easy["model"], agy_easy["options"]) == (
        "pi",
        "antigravity/claude-sonnet-5-5",
        {"thinking": "low"},
    )


def test_google_neon_blocked_falls_back_to_helium():
    q = _base_quota()
    q["google"]["model_cooldowns"] = {"gemini-4-neon": {"cooldown_until": "2026-12-27T14:00:00Z"}}
    q["google"]["models"]["gemini-4-neon"] = {"healthy": False, "blocked": True, "pct": 0}
    pools = pools_mod.evaluate_pools(q, now=NOW)
    routing = route_mod.build_routing(
        pools, hosts=(cfg_mod.Host("local"),), limits=cfg_mod.Limits()
    )
    for tc in ("review", "hard_code", "audit"):
        g = next(c for c in routing["local"][tc] if c["pool"] == "google")
        assert g["model"] == "google/gemini-helium"


def test_routing_closes_unreachable_host_and_breaches_only_mcp_threads():
    pools = pools_mod.evaluate_pools(_base_quota(), now=NOW)
    pools["google"]["model_cooldowns"] = {
        "gemini-4-neon": {"cooldown_until": "2026-12-27T14:00:00Z"}
    }
    hosts_data = {
        "local": {
            "threads": [
                {
                    "threadId": "mcp:t1",
                    "title": "neon agent worker",
                    "provider": "pi",
                    "model": "google/gemini-4-neon",
                    "status": "running",
                },
                {
                    "threadId": "mcp:t2",
                    "title": "neon queued worker",
                    "provider": "pi",
                    "model": "google/gemini-4-neon",
                    "status": "queued",
                },
                {
                    "threadId": "user-thread-1",
                    "title": "owner neon thread",
                    "provider": "pi",
                    "model": "google/gemini-4-neon",
                    "status": "running",
                },
                {
                    "threadId": "mcp:t3",
                    "title": "helium worker",
                    "provider": "pi",
                    "model": "google/gemini-helium",
                    "status": "running",
                },
            ]
        },
        "remote": {"error": "timed out", "threads": []},
    }
    routing = route_mod.build_routing(
        pools,
        hosts=(cfg_mod.Host("local"), cfg_mod.Host("remote", "ssh", "u@h")),
        hosts_data=hosts_data,
    )
    assert all(v == [] for v in routing["remote"].values())
    breaches = route_mod.find_stop_limit_breaches(hosts_data, pools, limits=cfg_mod.Limits())
    assert [b["threadId"] for b in breaches] == ["mcp:t1", "mcp:t2"]


@pytest.mark.parametrize(
    ("raw_err", "msg_model", "exp_model", "exp_daily", "exp_secs"),
    [
        (
            _nested_429(
                "GenerateRequestsPerDay", "gemini-4-neon", "75600s", "Limit: 100 per day"
            ),
            None,
            "gemini-4-neon",
            True,
            75600.0,
        ),
        (
            "429 RESOURCE_EXHAUSTED retry in 45m model: gemini-helium",
            "gemini-4-neon",
            "gemini-helium",
            False,
            2700.0,
        ),
        ("429 rate limit exceeded", "google/gemini-helium", "gemini-helium", False, 600.0),
        ("500 internal error", "gemini-4-neon", None, None, None),
    ],
)
def test_parse_google_429_cases(raw_err, msg_model, exp_model, exp_daily, exp_secs):
    parsed = scan_mod.parse_google_429(raw_err, msg_model, NOW)
    if exp_model is None:
        assert parsed is None
    else:
        assert (parsed["model"], parsed["is_daily"], parsed["retry_after_secs"]) == (
            exp_model,
            exp_daily,
            exp_secs,
        )


def test_google_429_isolation_precedence_unscoped_and_clear(tmp_path):
    auth = tmp_path / "auth.json"
    auth.write_text(json.dumps({"google": {"key": "placeholder"}}), encoding="utf-8")
    daily = scan_mod.parse_google_429(
        _nested_429("PerDay", "gemini-4-neon", "7200s", "Limit: 100 per day"),
        "gemini-4-neon",
        NOW - timedelta(minutes=30),
    )
    short = scan_mod.parse_google_429(
        "429 retry in 10m model: gemini-4-neon", "gemini-4-neon", NOW - timedelta(minutes=5)
    )
    agg = pools_mod.aggregate_google_quota(
        [
            {
                "reqs": 2,
                "spent": 1.0,
                "cacheRead": 50,
                "promptTokens": 100,
                "latestOkByModel": {},
                "errors": [daily, short],
            }
        ],
        auth_path=auth,
        now=NOW,
    )
    assert agg["model_cooldowns"]["gemini-4-neon"]["is_daily"] is True
    assert agg["models"]["gemini-4-neon"]["blocked"] is True
    assert agg["models"]["gemini-helium"]["healthy"] is True

    # Newer success clears neon; aborted does not.
    cleared = pools_mod.aggregate_google_quota(
        [
            {
                "reqs": 2,
                "spent": 1.0,
                "cacheRead": 0,
                "promptTokens": 0,
                "latestOkByModel": {"gemini-4-neon": NOW.timestamp() - 60},
                "errors": [daily],
            }
        ],
        auth_path=auth,
        now=NOW,
    )
    assert cleared["models"]["gemini-4-neon"]["healthy"] is True

    unscoped = scan_mod.parse_google_429(
        "429 RESOURCE_EXHAUSTED retry in 30m", None, NOW - timedelta(minutes=5)
    )
    blocked_all = pools_mod.aggregate_google_quota(
        [
            {
                "reqs": 1,
                "spent": 1.0,
                "cacheRead": 0,
                "promptTokens": 0,
                "latestOkByModel": {},
                "errors": [unscoped],
            }
        ],
        auth_path=auth,
        now=NOW,
    )
    assert blocked_all["unscoped_429"] is True
    assert blocked_all["healthy_models"] == []


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("pr-open: PR #1 ready to merge", "merge"),
        ("pr-open: [ci] PR #2 checks running", "ci"),
        ("pr-open: [fixes-queued] PR #2 fix lint", "fix"),
        ("pr-open: [ready-for-recheck] PR #3 recheck", "recheck"),
        ("pr-open: [hold] PR #4 wait", "hold"),
        ("pr-open: PR #5 waiting review", "review"),
        ("merged: PR #6 not deployed yet", "deploy"),
        ("merged: PR #7 live", "finished"),
        ("abandoned: old idea", "finished"),
        ("running: active", "running"),
        ("paused: later", "later"),
    ],
)
def test_queue_stage_classification(state, expected):
    assert ren_mod.stage_of(state) == expected


def test_parse_queue_tables_and_inbox_baseline_preserved_on_error(tmp_path):
    md = (
        "## Goals\n| # | Repo | Host | State | Note |\n|---|---|---|---|---|\n"
        "| 1 | app | local | pr-open: PR #1 ready to merge | ok |\n"
        "## Additional\n| Repo | Note | State | Extra |\n|---|---|---|---|\n"
        "| extra | - | done: shipped | - |\n"
        "## Tracked\n| Name | Host | State | Extra |\n|---|---|---|---|\n"
        "| infra | rem | paused: wait | - |\n"
    )
    bold, extra = ren_mod.parse_queue_tables(md)
    assert [r["name"] for r in bold] == ["app"]
    assert [r["name"] for r in extra] == ["extra", "infra"]

    state_file = tmp_path / "inbox.json"
    baseline = {
        "t1": {
            "threadId": "t1",
            "title": "💬 hi",
            "kind": "chat",
            "itemCount": 1,
            "maxOrdinal": 1,
        }
    }
    state_file.write_text(json.dumps(baseline), encoding="utf-8")
    err = inbox_mod.diff_inbox({"error": "ssh failed", "inboxRaw": []}, state_path=state_file)
    assert err["error"] == "ssh failed"
    assert json.loads(state_file.read_text(encoding="utf-8")) == baseline

    peek = inbox_mod.diff_inbox(
        {
            "inboxRaw": [
                {
                    "threadId": "t1",
                    "title": "💬 hi",
                    "kind": "chat",
                    "itemCount": 2,
                    "maxOrdinal": 2,
                    "lastPreview": "new",
                }
            ]
        },
        state_path=state_file,
        peek=True,
    )
    assert len(peek["newChats"]) == 1
    assert json.loads(state_file.read_text(encoding="utf-8")) == baseline


def test_sqlite_read_only_and_wal_copy(tmp_path):
    db = tmp_path / "statev2.sqlite"
    _make_db(
        db,
        threads=[("t1", "Active", "pi", "pi", NOW_ISO, NOW_ISO)],
        runs=[
            (
                "r1",
                "t1",
                1,
                "pi",
                "pi",
                "running",
                None,
                json.dumps({"model": "google/gemini-4-neon"}),
            )
        ],
    )
    before = sorted(p.name for p in tmp_path.iterdir())
    res = scan_mod.run_scan(
        {"dbPath": str(db), "excludeThreadIds": [], "inboxProviders": [], "inboxPrefixes": []}
    )
    after = sorted(p.name for p in tmp_path.iterdir())
    assert before == after
    assert [t["threadId"] for t in res["threads"]] == ["t1"]


def test_ssh_scan_uses_separator_and_read_quota_rejects_non_finite(tmp_path):
    cfg = _cfg(tmp_path)
    host = cfg_mod.Host("box", "ssh", "user@box.invalid")
    fake = subprocess.CompletedProcess([], 0, stdout='["not-a-dict"]', stderr="")
    with mock.patch("cptn_fleet.monitor.subprocess.run", return_value=fake) as run_mock:
        res = mon_mod.scan_host(host, cfg, now=NOW)
    cmd = run_mock.call_args.args[0]
    assert cmd[cmd.index("--") + 1] == "user@box.invalid"
    assert cmd[-2] == "-"
    assert "def run_scan(" in run_mock.call_args.kwargs["input"]
    assert "error" in res

    bad_qa = subprocess.CompletedProcess(
        [],
        0,
        stdout='{"providers":[{"provider":"claude","windows":[{"id":"five_hour","percentRemaining":NaN}]}]}',
        stderr="",
    )
    with mock.patch("cptn_fleet.pools.shutil.which", return_value="/usr/bin/quota-axi"):
        with mock.patch("cptn_fleet.pools.subprocess.run", return_value=bad_qa):
            q = pools_mod.read_quota(cfg, google_summaries=[], now=NOW)
    assert "non-finite" in q["error"]


def test_full_run_two_fake_hosts_and_starters(tmp_path):
    db = tmp_path / "local.sqlite"
    _make_db(
        db,
        threads=[
            ("t-run", "Worker <script>", "pi", "pi", NOW_ISO, NOW_ISO),
            ("t-chat", "💬 Hey", "inbox-bot", "inbox-bot", NOW_ISO, NOW_ISO),
        ],
        runs=[
            (
                "r-run",
                "t-run",
                1,
                "pi",
                "pi",
                "running",
                None,
                json.dumps({"model": "google/gemini-4-neon"}),
            )
        ],
        items=[
            (
                "i1",
                "t-chat",
                "r1",
                1,
                "user_message",
                "done",
                json.dumps({"text": "<b>alert</b>"}),
            )
        ],
    )
    sessions = tmp_path / "sessions"
    _write_pi_session(
        sessions / "s.jsonl", [_pi_msg("2026-12-27T10:00:00Z", "google/gemini-4-neon", cost=4.5)]
    )
    auth = tmp_path / "auth.json"
    auth.write_text(json.dumps({"google": {"key": "placeholder"}}), encoding="utf-8")
    queue = tmp_path / "queue.md"
    queue.write_text(
        "## Goals\n| # | Repo | Host | State | Note |\n|---|---|---|---|---|\n| 1 | app | local | pr-open: PR #7 ready to merge | ok |\n",
        encoding="utf-8",
    )
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "hosts": [
                    {
                        "name": "local",
                        "type": "local",
                        "dbPath": str(db),
                        "googleSessionsDir": str(sessions),
                    },
                    {"name": "down", "type": "ssh", "target": "user@down.invalid"},
                ],
                "inboxHost": "local",
                "inboxProviders": ["inbox-bot"],
                "inboxPrefixes": ["💬"],
                "stateDir": str(tmp_path / "state"),
                "googleAuthPath": str(auth),
                "queuePath": str(queue),
                "repoOwner": "octo",
                "timezone": "Europe/Bucharest",
                "extraLinks": [
                    {"label": "Bad", "url": "javascript:alert(1)"},
                    {"label": "Docs", "url": "https://example.com"},
                ],
            }
        ),
        encoding="utf-8",
    )
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    qa_stub = stub_bin / "quota-axi"
    qa_stub.write_text(
        "#!/bin/sh\necho '"
        + json.dumps(
            {
                "providers": [
                    {
                        "provider": "claude",
                        "windows": [
                            {
                                "id": "five_hour",
                                "percentRemaining": 60,
                                "resetsAt": "2026-12-27T15:00:00Z",
                            },
                            {
                                "id": "seven_day",
                                "percentRemaining": 60,
                                "resetsAt": "2026-12-30T00:00:00Z",
                            },
                        ],
                    }
                ]
            }
        )
        + "'\n",
        encoding="utf-8",
    )
    ssh_stub = stub_bin / "ssh"
    ssh_stub.write_text("#!/bin/sh\necho 'connect timeout' >&2\nexit 255\n", encoding="utf-8")
    qa_stub.chmod(0o755)
    ssh_stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{stub_bin}:{os.environ['PATH']}"}

    proc = subprocess.run(
        [sys.executable, str(MONITOR_BIN), "--config", str(cfg_file)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["hosts"]["down"]["error"]
    assert data["quota"]["google"]["spent_by_host"]["down"] is None
    assert data["quota"]["google"]["spend_complete"] is False
    assert data["routing"]["down"]["review"] == []

    md_path = tmp_path / "state" / "fleet-status.md"
    assert md_path.is_file()
    page = md_path.read_text(encoding="utf-8")
    assert "# 1 PR is ready for you to merge." in page
    assert "Worker \\<script\\>" in page and "<script>" not in page
    assert "javascript:" not in page and "[Docs](https://example.com)" in page
    assert "spend missing for Down" in page

    rproc = subprocess.run(
        [sys.executable, str(RENDER_BIN), "--config", str(cfg_file), "--note", "Note <i>x</i>"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert rproc.returncode == 0, rproc.stderr
    assert r"Note \<i\>x\</i\>" in md_path.read_text(encoding="utf-8")


def test_render_markdown_escapes_hostile_text_and_handles_stale_and_dst():
    q = _base_quota(measured_at="2026-12-27T11:00:00Z")
    queue_md = (
        "## Goals\n| # | Repo | Host | State | Note |\n|---|---|---|---|---|\n"
        "| 1 | app | local | pr-open: [ci] PR #10 (draft) checks run | ok |\n"
        "| 2 | app | local | pr-open: PR #11 (`abc123`) [x](javascript:1) <img> `bad $5 ~t~ | ok |\n"
    )
    payload = {
        "measuredAt": "2026-12-27T11:00:00Z",
        "hosts": {
            "local": {
                "threads": [
                    {
                        "title": "job | <img src=x>",
                        "provider": "pi",
                        "model": "google/gemini-4-neon",
                        "status": "failed",
                        "alerts": ["<b>err</b>"],
                    }
                ]
            }
        },
        "inbox": {"trackedCount": 1, "newChats": [{"title": "<s>c</s>", "preview": "<i>p</i>"}]},
        "pools": pools_mod.evaluate_pools(q, now=NOW),
        "routing": {"local": {"review": [{"model": "gpt-6.2-sol"}]}},
        "stopLimitBreaches": [],
    }
    page = ren_mod.render_markdown(
        payload,
        note="See `/tmp/report.md` and ![pic](https://evil.invalid/a.png) and https://example.com/ok.",
        queue_md=queue_md,
        repo_owner="octo",
        tz_name="Europe/Bucharest",
        now=NOW,
    )
    assert "## Read, CI still runs (1)" in page
    assert "**[app #10](https://github.com/octo/app/pull/10)**" in page
    assert "\n  *Local, draft*" in page
    assert "[report.md](/tmp/report.md)" in page
    assert "[https://example.com/ok](https://example.com/ok)." in page
    assert r"\[x\](javascript:1)" in page
    assert r"!\[" in page and "![pic](" not in page
    assert r"\<img\>" in page and r"\<b\>err\</b\>" in page
    assert r"job \| \<img src=x\>" in page
    assert r"\`bad" in page and r"\$5" in page and r"\~t\~" in page
    assert ren_mod.inline_md("a|b `x|y`") == r"a\|b `x\|y`"
    assert not re.search(r"(?<!\\)<", page)
    assert "No current data (last: 2026-12-27 13:00)" in page
    assert "Next model for each task" not in page
    assert "\n\n| Provider | Left | State |" in page
    assert "\n\n- **" in page
    assert (
        ren_mod._clock(datetime(2026, 3, 29, 0, 30, tzinfo=UTC), 60, ZoneInfo("Europe/Bucharest"))
        == "04:30"
    )
    assert mon_mod._find_render_script() == RENDER_BIN
