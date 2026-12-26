"""Unit tests for CPTN fleet tooling (fleet-monitor, render-status-html, thread-usage)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import pathlib
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load(rel_path: str, name: str):
    path = REPO_ROOT / rel_path
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


FM = _load("bin/executable_fleet-monitor.py", "fleet_monitor_test")
RH = _load("bin/executable_render-status-html.py", "render_status_html_test")
TU = _load("bin/executable_thread-usage.py", "tu_test")


def _nested_429_error(
    model: str = "gemini-4-neon",
    quota_id: str = "GenerateRequestsPerDayPerProjectPerModel-PaidTier3",
    quota_value: str = "400",
    retry_delay: str = "80548s",
    description: str = "Generate content requests per day limit exceeded on Tier 3.",
) -> str:
    inner = {
        "error": {
            "code": 429,
            "message": (
                f"You exceeded your current quota.\n"
                f"* Quota exceeded for metric: generate_content_paid_tier_3_requests, "
                f"limit: {quota_value}, model: {model}, description: {description}\n"
                f"Please retry in 22h22m28s."
            ),
            "status": "RESOURCE_EXHAUSTED",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [
                        {
                            "description": description,
                            "quotaId": quota_id,
                            "quotaDimensions": {"location": "global", "model": model},
                            "quotaValue": quota_value,
                        }
                    ],
                },
                {
                    "@type": "type.googleapis.com/google.rpc.RetryInfo",
                    "retryDelay": retry_delay,
                },
            ],
        }
    }
    return json.dumps(
        {"error": {"message": json.dumps(inner), "code": 429, "status": "Too Many Requests"}}
    )


def _write_pi_session(path: pathlib.Path, events: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")


def _base_quota(**overrides) -> dict:
    q = {
        "claude": {
            "stale": False,
            "windows": {"five_hour": 70, "seven_day": 70},
            "minutesToReset": {"five_hour": 240},
        },
        "codex": {
            "stale": False,
            "windows": {"five_hour": 80, "weekly": 70},
            "minutesToReset": {"five_hour": 240},
        },
        "agy": {
            "stale": False,
            "windows": {
                "gemini_5h": 80,
                "gemini_weekly": 80,
                "claude_gpt_5h": 80,
                "claude_gpt_weekly": 80,
            },
            "minutesToReset": {"gemini_5h": 240, "gemini_weekly": 900, "claude_gpt_5h": 240},
        },
        "google": {
            "key_ok": True,
            "pct": 60,
            "budget_pct": 60,
            "reqs": 100,
            "spent_usd": 20.0,
            "cache_pct": 92.5,
            "recent_429": False,
            "unscoped_429": False,
            "model_cooldowns": {},
            "models": {
                "gemini-4-neon": {"healthy": True, "blocked": False, "pct": 60},
                "gemini-helium": {"healthy": True, "blocked": False, "pct": 60},
            },
        },
    }
    q.update(overrides)
    return q


# --- fleet-monitor: config & 5-pool routing ---


def test_parse_host_spec_and_config_defaults(tmp_path: pathlib.Path, monkeypatch):
    monkeypatch.setenv("CPTN_FLEET_CONFIG", str(tmp_path / "missing.json"))
    cfg = FM.load_config()
    assert cfg["hosts"] == [{"name": "local", "type": "local"}]
    assert cfg["excludeThreadIds"] == []
    assert cfg["inboxEnvId"] == ""
    assert "configPath" not in cfg

    with pytest.raises(FileNotFoundError):
        FM.load_config(tmp_path / "explicit-missing.json")

    assert FM.parse_host_spec("mac=local") == {"name": "mac", "type": "local"}
    assert FM.parse_host_spec("vps=ssh://ops@host.example") == {
        "name": "vps",
        "type": "ssh",
        "target": "ops@host.example",
    }
    with pytest.raises(ValueError):
        FM.parse_host_spec("bad-spec")
    with pytest.raises(ValueError):
        FM.parse_host_spec("bad=http://nope")
    with pytest.raises(ValueError):
        FM.parse_host_spec("bad=ssh://-oProxyCommand=id")


def test_five_pool_routing_and_expiring_5h_priority():
    q = _base_quota()
    q["claude"]["minutesToReset"]["five_hour"] = 45
    q["codex"]["windows"]["five_hour"] = 40
    q["codex"]["minutesToReset"]["five_hour"] = 45
    pools = FM.evaluate_pools(q)

    assert pools["claude"]["expiring_5h"] is True
    assert pools["codex"]["expiring_5h"] is True
    assert pools["codex"]["healthy"] is True

    hosts = [
        {
            "name": "workstation",
            "type": "local",
            "nativeAntigravity": True,
            "claudeEasyViaPi": True,
        },
        {"name": "server", "type": "ssh", "nativeAntigravity": False, "claudeEasyViaPi": False},
    ]
    routing = FM.build_routing(pools, hosts=hosts)

    # Expiring Claude 5h window moves ahead of non-expiring pools for hard/easy code.
    assert routing["workstation"]["hard_code"][0]["pool"] == "claude"
    assert routing["workstation"]["easy_code"][0]["pool"] == "claude"
    assert routing["workstation"]["easy_code"][0]["instanceId"] == "pi"
    assert routing["server"]["easy_code"][0]["instanceId"] == "claudeAgent"

    # Codex still leads review, and never preempts coding while reviews may wait.
    assert routing["workstation"]["review"][0]["pool"] == "codex"

    # Host capability toggles antigravity vs pi for agy_claude.
    ws_agy_c = next(c for c in routing["workstation"]["hard_code"] if c["pool"] == "agy_claude")
    srv_agy_c = next(c for c in routing["server"]["hard_code"] if c["pool"] == "agy_claude")
    assert ws_agy_c["instanceId"] == "antigravity"
    assert ws_agy_c["single_thread_only"] is True
    assert srv_agy_c["instanceId"] == "pi"
    assert all(c["pool"] != "agy_claude" for c in routing["workstation"]["audit"])


def test_tight_pool_demoted_and_codex_continue_vs_start():
    q = _base_quota()
    q["agy"]["windows"]["gemini_weekly"] = 23  # within 5 pts of 20% stop
    q["codex"]["windows"]["five_hour"] = 35  # > 30 continue, < 40 start (not expiring)
    pools = FM.evaluate_pools(q)

    assert pools["codex"]["healthy"] is False
    assert pools["codex"]["continue_ok"] is True
    assert pools["codex"]["stop_limit"]["start_five_hour"] == 40
    assert pools["codex"]["stop_limit"]["five_hour"] == 30
    routing = FM.build_routing(pools)
    assert routing["local"]["hard_code"][0]["pool"] == "google"
    assert routing["local"]["review"][0]["pool"] == "google"

    # Running codex thread at 35% 5h is NOT a stop-limit breach because continue_ok is True.
    hosts_data = {
        "local": {
            "threads": [
                {
                    "threadId": "t1",
                    "title": "Review PR",
                    "provider": "codex",
                    "model": "gpt-6.2-sol",
                    "status": "running",
                }
            ]
        }
    }
    assert FM.find_stop_limit_breaches(hosts_data, pools) == []

    # At 40% 5h, Codex starts new work again.
    q["codex"]["windows"]["five_hour"] = 40
    assert FM.evaluate_pools(q)["codex"]["healthy"] is True


def test_claude_low_5h_and_last_30m_no_floor():
    q = _base_quota()
    q["claude"]["windows"] = {"five_hour": 12, "seven_day": 50}
    q["claude"]["minutesToReset"] = {"five_hour": 120, "seven_day": 600}
    p_mid = FM.evaluate_pools(q)["claude"]
    assert p_mid["healthy"] is False  # < 15% start
    assert p_mid["continue_ok"] is True  # > 10% stop
    assert p_mid["stop_limit"]["five_hour"] == 10
    assert p_mid["stop_limit"]["start_five_hour"] == 15
    assert p_mid["weekly_min_to_reset"] == 600

    # At 10% 5h outside the last 30m, running Claude work breaches the stop limit.
    q["claude"]["windows"]["five_hour"] = 10
    p_stop = FM.evaluate_pools(q)
    assert p_stop["claude"]["continue_ok"] is False
    hosts_data = {
        "local": {
            "threads": [
                {
                    "threadId": "c-run",
                    "title": "Claude task",
                    "provider": "claudeAgent",
                    "model": "claude-opus-5-6",
                    "status": "running",
                }
            ]
        }
    }
    assert [b["threadId"] for b in FM.find_stop_limit_breaches(hosts_data, p_stop)] == ["c-run"]

    # In the last 30m before reset, no floor blocks running work and start allows > 3%.
    q["claude"]["windows"]["five_hour"] = 5
    q["claude"]["minutesToReset"]["five_hour"] = 25
    p_last = FM.evaluate_pools(q)["claude"]
    assert p_last["continue_ok"] is True
    assert p_last["healthy"] is True
    assert p_last["stop_limit"]["five_hour"] == 0
    assert p_last["expiring_5h"] is True
    assert FM.find_stop_limit_breaches(hosts_data, {"claude": p_last}) == []

    # Weekly floor (40%) still blocks Claude even in the last 30m.
    q["claude"]["windows"]["seven_day"] = 40
    p_wk = FM.evaluate_pools(q)["claude"]
    assert p_wk["continue_ok"] is False
    assert p_wk["healthy"] is False


def test_google_host_start_and_stop_limits_configurable(tmp_path: pathlib.Path, monkeypatch):
    hosts = [
        {"name": "host_a", "type": "local"},
        {"name": "host_b", "type": "ssh", "target": "ops@host-b.example"},
    ]
    q = _base_quota()
    q["google"].update(
        {
            "spent_usd": 52.0,
            "day_usd": 100.0,
            "spent_by_host": {"host_a": 40.0, "host_b": 12.0},
            "spend_complete": True,
        }
    )
    pools = FM.evaluate_pools(q)
    assert pools["google"]["healthy"] is True
    assert pools["google"]["max_concurrent"] == 3
    assert pools["google"]["stop_limit"]["pct"] == 5

    # host_a hit the $40 start limit: no new Google worker on host_a, host_b stays open.
    routing = FM.build_routing(pools, hosts=hosts)
    assert all(c["pool"] != "google" for c in routing["host_a"]["easy_code"])
    assert any(c["pool"] == "google" for c in routing["host_b"]["easy_code"])

    # Running worker on host_a at $40 (< $46 stop) is NOT a breach yet.
    running_hosts = {
        "host_a": {
            "threads": [
                {
                    "threadId": "g-a",
                    "title": "Google work A",
                    "provider": "pi",
                    "model": "google/gemini-helium",
                    "status": "running",
                }
            ]
        },
        "host_b": {
            "threads": [
                {
                    "threadId": "g-b",
                    "title": "Google work B",
                    "provider": "pi",
                    "model": "google/gemini-helium",
                    "status": "running",
                }
            ]
        },
    }
    assert FM.find_stop_limit_breaches(running_hosts, pools) == []

    # At $46 host spend, host_a breaches the stop limit while host_b does not.
    q["google"]["spent_by_host"]["host_a"] = 46.0
    pools_stop = FM.evaluate_pools(q)
    assert [b["threadId"] for b in FM.find_stop_limit_breaches(running_hosts, pools_stop)] == [
        "g-a"
    ]

    # Custom host limits via config / env vars override defaults.
    cfg_path = tmp_path / "fleet.json"
    cfg_path.write_text(
        json.dumps({"googleHostStartUsd": 30.0, "googleHostStopUsd": 35.0}),
        encoding="utf-8",
    )
    cfg = FM.load_config(cfg_path)
    assert cfg["googleHostStartUsd"] == 30.0
    assert cfg["googleHostStopUsd"] == 35.0

    monkeypatch.setenv("CPTN_FLEET_GOOGLE_HOST_START_USD", "25")
    monkeypatch.setenv("CPTN_FLEET_GOOGLE_HOST_STOP_USD", "32")
    cfg_env = FM.load_config(cfg_path)
    assert cfg_env["googleHostStartUsd"] == 25.0
    assert cfg_env["googleHostStopUsd"] == 32.0

    # Total spend between start ($88) and stop ($95) pauses new starts without breaching.
    q["google"].update({"spent_usd": 90.0, "spent_by_host": {"host_a": 45.0, "host_b": 45.0}})
    pools_mid = FM.evaluate_pools(q)
    assert pools_mid["google"]["healthy"] is False
    assert pools_mid["google"]["continue_ok"] is True
    assert FM.find_stop_limit_breaches(running_hosts, pools_mid) == []

    # Missing host spend blocks new starts while preserving continue_ok.
    q["google"].update({"spent_usd": 20.0, "spend_complete": False})
    pools_inc = FM.evaluate_pools(q)
    assert pools_inc["google"]["healthy"] is False
    assert pools_inc["google"]["continue_ok"] is True


# --- fleet-monitor: per-model Google Pi 429 isolation ---


def test_parse_google_429_nested_and_fallbacks():
    ts = datetime(2026, 12, 26, 9, 37, 31, tzinfo=timezone.utc)
    parsed = FM.parse_google_429(_nested_429_error(), "google/gemini-4-neon", ts)
    assert parsed is not None
    assert parsed["model"] == "gemini-4-neon"
    assert parsed["quota_id"] == "GenerateRequestsPerDayPerProjectPerModel-PaidTier3"
    assert parsed["quota_value"] == 400
    assert parsed["is_daily"] is True
    assert parsed["retry_after_secs"] == 80548.0

    plain = FM.parse_google_429(
        "HTTP 429 rate limit exceeded. Please retry in 1h30m.", "gemini-helium", ts
    )
    assert plain is not None
    assert plain["model"] == "gemini-helium"
    assert plain["retry_after_secs"] == 5400.0
    assert plain["is_daily"] is True

    sub_sec = FM.parse_google_429(
        "HTTP 429 rate limit exceeded. Please retry in 500ms.", "gemini-helium", ts
    )
    assert sub_sec is not None
    assert sub_sec["retry_after_secs"] == 1.0
    assert sub_sec["is_daily"] is False

    generic = FM.parse_google_429("RESOURCE_EXHAUSTED: try again later", "", ts)
    assert generic is not None
    assert generic["model"] is None
    assert generic["retry_after_secs"] == FM.DEFAULT_429_COOLDOWN_SECS

    assert FM.parse_google_429("network timeout", "gemini-helium", ts) is None


def test_google_neon_daily_rpd_keeps_helium_routable(tmp_path: pathlib.Path):
    now = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
    auth = tmp_path / "auth.json"
    auth.write_text(json.dumps({"google": {"key": "fake-key-for-test"}}), encoding="utf-8")
    sessions = tmp_path / "sessions"
    _write_pi_session(
        sessions / "s1.jsonl",
        [
            {
                "type": "message",
                "timestamp": "2026-12-26T09:00:00Z",
                "message": {
                    "role": "assistant",
                    "provider": "google",
                    "model": "gemini-helium",
                    "stopReason": "stop",
                    "usage": {
                        "input": 100,
                        "cacheRead": 900,
                        "cacheWrite": 0,
                        "cost": {"total": 10.0},
                    },
                },
            },
            # 2h22m before `now` - proves daily cap persists past 10 minutes!
            {
                "type": "message",
                "timestamp": "2026-12-26T09:37:31Z",
                "message": {
                    "role": "assistant",
                    "provider": "google",
                    "model": "gemini-4-neon",
                    "stopReason": "error",
                    "errorMessage": _nested_429_error(
                        model="gemini-4-neon", retry_delay="80548s"
                    ),
                },
            },
            # Newer success on helium MUST NOT clear neon's daily cooldown.
            {
                "type": "message",
                "timestamp": "2026-12-26T11:30:00Z",
                "message": {
                    "role": "assistant",
                    "provider": "google",
                    "model": "gemini-helium",
                    "stopReason": "stop",
                    "usage": {"input": 50, "cacheRead": 450, "cost": {"total": 5.0}},
                },
            },
        ],
    )

    g = FM.scan_google_quota(sessions_dir=sessions, auth_path=auth, daily_usd=50.0, now=now)
    assert g["key_ok"] is True
    assert g["spent_usd"] == 15.0
    assert g["budget_pct"] == 70
    assert g["pct"] == 70
    assert g["unscoped_429"] is False
    assert g["recent_429"] is True
    assert "gemini-4-neon" in g["model_cooldowns"]
    assert "gemini-helium" not in g["model_cooldowns"]
    assert g["models"]["gemini-4-neon"]["healthy"] is False
    assert g["models"]["gemini-helium"]["healthy"] is True

    q = _base_quota(google=g)
    pools = FM.evaluate_pools(q)
    assert pools["google"]["healthy"] is True

    routing = FM.build_routing(pools)
    assert all(c["pool"] != "google" for c in routing["local"]["review"])
    assert all(c["pool"] != "google" for c in routing["local"]["hard_code"])
    assert all(c["pool"] != "google" for c in routing["local"]["audit"])
    assert any(
        c["pool"] == "google" and c["model"] == "google/gemini-helium"
        for c in routing["local"]["easy_code"]
    )

    # Stop-limit breach flags running neon, NOT running helium.
    hosts_data = {
        "local": {
            "threads": [
                {
                    "threadId": "t-helium",
                    "title": "Easy fix",
                    "provider": "pi",
                    "model": "google/gemini-helium",
                    "status": "running",
                },
                {
                    "threadId": "t-neon",
                    "title": "Hard fix",
                    "provider": "pi",
                    "model": "google/gemini-4-neon",
                    "status": "running",
                },
            ]
        }
    }
    breaches = FM.find_stop_limit_breaches(hosts_data, pools)
    assert [b["threadId"] for b in breaches] == ["t-neon"]

    # After reset expires, neon becomes routable again.
    after_reset = now + timedelta(hours=24)
    g_after = FM.scan_google_quota(
        sessions_dir=sessions, auth_path=auth, daily_usd=50.0, now=after_reset
    )
    assert g_after["model_cooldowns"] == {}
    assert g_after["models"]["gemini-4-neon"]["healthy"] is True


def test_google_helium_429_keeps_neon_routable_and_same_model_success_clears(
    tmp_path: pathlib.Path,
):
    now = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
    auth = tmp_path / "auth.json"
    auth.write_text(json.dumps({"google": "fake-key"}), encoding="utf-8")
    sessions = tmp_path / "sessions"
    _write_pi_session(
        sessions / "s1.jsonl",
        [
            {
                "type": "message",
                "timestamp": "2026-12-26T11:55:00Z",
                "message": {
                    "role": "assistant",
                    "provider": "google",
                    "model": "gemini-helium",
                    "stopReason": "error",
                    "errorMessage": _nested_429_error(model="gemini-helium", retry_delay="3600s"),
                },
            }
        ],
    )
    g = FM.scan_google_quota(sessions_dir=sessions, auth_path=auth, now=now)
    pools = FM.evaluate_pools(_base_quota(google=g))
    routing = FM.build_routing(pools)
    assert any(
        c["pool"] == "google" and c["model"] == "google/gemini-4-neon"
        for c in routing["local"]["hard_code"]
    )
    assert any(
        c["pool"] == "google" and c["model"] == "google/gemini-4-neon"
        for c in routing["local"]["review"]
    )
    assert all(c["pool"] != "google" for c in routing["local"]["easy_code"])
    assert all(c["pool"] != "google" for c in routing["local"]["audit"])

    # A later success on gemini-helium clears gemini-helium's cooldown.
    _write_pi_session(
        sessions / "s2.jsonl",
        [
            {
                "type": "message",
                "timestamp": "2026-12-26T11:58:00Z",
                "message": {
                    "role": "assistant",
                    "provider": "google",
                    "model": "gemini-helium",
                    "stopReason": "stop",
                    "usage": {"input": 10, "cacheRead": 0, "cost": {"total": 0.1}},
                },
            }
        ],
    )
    g2 = FM.scan_google_quota(sessions_dir=sessions, auth_path=auth, now=now)
    assert g2["model_cooldowns"] == {}
    assert g2["models"]["gemini-helium"]["healthy"] is True


def test_google_unscoped_429_and_both_models_blocked():
    pools_unscoped = FM.evaluate_pools(
        _base_quota(
            google={
                "key_ok": True,
                "pct": 0,
                "budget_pct": 80,
                "unscoped_429": True,
                "model_cooldowns": {},
                "models": {
                    "gemini-4-neon": {"healthy": False, "blocked": True, "pct": 0},
                    "gemini-helium": {"healthy": False, "blocked": True, "pct": 0},
                },
            }
        )
    )
    assert pools_unscoped["google"]["healthy"] is False
    assert pools_unscoped["google"]["pct"] == 0

    pools_both = FM.evaluate_pools(
        _base_quota(
            google={
                "key_ok": True,
                "pct": 80,
                "budget_pct": 80,
                "unscoped_429": False,
                "model_cooldowns": {"gemini-4-neon": {}, "gemini-helium": {}},
                "models": {
                    "gemini-4-neon": {"healthy": False, "blocked": True, "pct": 0},
                    "gemini-helium": {"healthy": False, "blocked": True, "pct": 0},
                },
            }
        )
    )
    assert pools_both["google"]["healthy"] is False


def test_google_aborted_does_not_clear_cooldown(tmp_path: pathlib.Path):
    now = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
    auth = tmp_path / "auth.json"
    auth.write_text(json.dumps({"google": "fake-key"}), encoding="utf-8")
    sessions = tmp_path / "sessions"
    _write_pi_session(
        sessions / "s1.jsonl",
        [
            {
                "type": "message",
                "timestamp": "2026-12-26T10:00:00Z",
                "message": {
                    "role": "assistant",
                    "provider": "google",
                    "model": "gemini-4-neon",
                    "stopReason": "error",
                    "errorMessage": _nested_429_error(
                        model="gemini-4-neon", retry_delay="72000s"
                    ),
                },
            },
            {
                "type": "message",
                "timestamp": "2026-12-26T11:30:00Z",
                "message": {
                    "role": "assistant",
                    "provider": "google",
                    "model": "gemini-4-neon",
                    "stopReason": "aborted",
                    "usage": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                },
            },
        ],
    )
    g = FM.scan_google_quota(sessions_dir=sessions, auth_path=auth, now=now)
    assert "gemini-4-neon" in g["model_cooldowns"]
    assert g["models"]["gemini-4-neon"]["healthy"] is False
    assert g["models"]["gemini-helium"]["healthy"] is True


def test_aggregate_google_quota_across_hosts(tmp_path: pathlib.Path):
    now = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
    auth = tmp_path / "auth.json"
    auth.write_text(json.dumps({"google": "fake-key"}), encoding="utf-8")
    local_summary = {
        "reqs": 100,
        "spent": 10.0,
        "cacheRead": 800,
        "promptTokens": 1000,
        "latestOkByModel": {},
        "errors": [],
    }
    remote_summary = {
        "reqs": 50,
        "spent": 5.0,
        "cacheRead": 1000,
        "promptTokens": 1000,
        "latestOkByModel": {"gemini-helium": now.timestamp()},
        "errors": [
            {
                "ts": "2026-12-26T09:37:31Z",
                "model": "gemini-4-neon",
                "errorMessage": _nested_429_error(model="gemini-4-neon", retry_delay="80548s"),
            }
        ],
    }
    g = FM.aggregate_google_quota(
        [local_summary, remote_summary], auth_path=auth, daily_usd=50.0, now=now
    )
    assert g["reqs"] == 150
    assert g["spent_usd"] == 15.0
    assert g["budget_pct"] == 70
    assert g["cache_pct"] == 90.0
    assert "gemini-4-neon" in g["model_cooldowns"]
    assert g["models"]["gemini-4-neon"]["healthy"] is False
    assert g["models"]["gemini-helium"]["healthy"] is True


def test_atomic_writes_ssh_separator_and_resilient_errors(tmp_path: pathlib.Path):
    seen_cmds: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        seen_cmds.append(list(cmd))
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)

    cfg = {
        "excludeThreadIds": [],
        "inboxProviders": ["mirage"],
        "inboxPrefixes": ["💬"],
        "googleSessionsDir": tmp_path / "sessions",
        "googleAuthPath": tmp_path / "auth.json",
        "googleDailyUsd": 50.0,
        "googleRpd": 10000,
        "googleModels": ("gemini-4-neon", "gemini-helium"),
    }
    with patch.object(FM.subprocess, "run", side_effect=fake_run):
        res = FM.scan_host({"name": "vps", "type": "ssh", "target": "ops@host.example"}, cfg)
    assert "error" in res
    assert res["threads"] == []
    assert "--" in seen_cmds[0]
    assert seen_cmds[0][seen_cmds[0].index("--") + 1] == "ops@host.example"
    # Ensure local sessions path is not sent to remote SSH host.
    assert str(tmp_path / "sessions") not in FM.build_remote_script(
        scan_google=True, google_sessions_dir=None
    )

    with patch.object(FM.subprocess, "run", side_effect=OSError("boom")):
        q = FM.read_quota(cfg, google_summaries=[])
    assert "error" in q
    assert "google" in q

    # Corrupt cache file warns instead of crashing render-status-html.
    cache_path = tmp_path / "cache.json"
    out_path = tmp_path / "out.html"
    cache_path.write_text("{not-json", encoding="utf-8")
    rc = RH.main(["--cache", str(cache_path), "--output", str(out_path)])
    assert rc == 0
    assert out_path.is_file()
    assert not list(tmp_path.glob(".*.tmp"))

    # Invalid explicit --monitor-json exits 1 without traceback.
    bad_mon = tmp_path / "bad.json"
    bad_mon.write_text("{bad", encoding="utf-8")
    assert RH.main(["--monitor-json", str(bad_mon), "--output", str(out_path)]) == 1

    # thread-usage rejects flag-like SSH targets and uses '--'.
    with pytest.raises(RuntimeError):
        TU.scan_remote_sessions("-oProxyCommand=id")
    tu_cmds: list[list[str]] = []

    def fake_tu_run(cmd, **kwargs):
        tu_cmds.append(list(cmd))
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)

    with (
        patch.object(TU.subprocess, "run", side_effect=fake_tu_run),
        pytest.raises(RuntimeError),
    ):
        TU.scan_remote_sessions("ops@host.example")
    assert "--" in tu_cmds[0]
    assert tu_cmds[0][tu_cmds[0].index("--") + 1] == "ops@host.example"


# --- fleet-monitor: Mirage inbox diffing & read-only sqlite scan ---


def test_mirage_inbox_diff_peek_and_updates(tmp_path: pathlib.Path):
    state = tmp_path / "state" / "inbox.json"
    raw1 = [
        {
            "threadId": "g1",
            "title": "💬 Team Chat",
            "kind": "gchat",
            "itemCount": 2,
            "maxOrdinal": 1,
            "lastPreview": "hello",
        }
    ]
    # peek=True must not create state file.
    d_peek = FM.diff_mirage_inbox(
        {"mirageInboxRaw": list(raw1)}, state_path=state, env_id="env-1", peek=True
    )
    assert d_peek["baselineInitialized"] is True
    assert not state.exists()

    # Non-peek writes baseline.
    FM.diff_mirage_inbox(
        {"mirageInboxRaw": list(raw1)}, state_path=state, env_id="env-1", peek=False
    )
    assert state.is_file()

    # Subsequent poll with updated gchat + new consult + new case.
    raw2 = [
        {
            "threadId": "g1",
            "title": "💬 Team Chat",
            "kind": "gchat",
            "itemCount": 4,
            "maxOrdinal": 3,
            "lastPreview": "new message",
        },
        {
            "threadId": "c1",
            "title": "🩺 Consult Alice",
            "kind": "consult",
            "itemCount": 1,
            "maxOrdinal": 0,
            "lastPreview": "please review",
        },
        {
            "threadId": "k1",
            "title": "🩺 Case 101",
            "kind": "case",
            "itemCount": 2,
            "maxOrdinal": 1,
            "lastPreview": "new case opened",
        },
    ]
    d2 = FM.diff_mirage_inbox(
        {"mirageInboxRaw": raw2}, state_path=state, env_id="env-1", peek=False
    )
    assert len(d2["newGchatMessages"]) == 1
    assert d2["newGchatMessages"][0]["newItems"] == 2
    assert "t3-thread://v2/env-1/g1" in d2["newGchatMessages"][0]["link"]
    assert len(d2["newConsults"]) == 1
    assert d2["newConsults"][0]["threadId"] == "c1"
    assert len(d2["newCases"]) == 1
    assert d2["newCases"][0]["threadId"] == "k1"

    # Case update is emitted rather than silently dropped.
    raw3 = list(raw2[:2]) + [{**raw2[2], "itemCount": 3, "maxOrdinal": 2, "lastPreview": "upd"}]
    d3 = FM.diff_mirage_inbox(
        {"mirageInboxRaw": raw3}, state_path=state, env_id="env-1", peek=True
    )
    assert len(d3["caseUpdates"]) == 1
    assert d3["caseUpdates"][0]["newItems"] == 1
    rendered_case = RH.render_html({"mirageInbox": d3})
    assert "Case updated:" in rendered_case
    assert "Case 101" in rendered_case

    # Missing inbox data reports error cleanly.
    err = FM.diff_mirage_inbox({"error": "ssh failed"}, state_path=state)
    assert err["error"] == "ssh failed"
    assert err["newGchatMessages"] == []
    assert err["newCases"] == []
    assert err["caseUpdates"] == []


def test_scan_local_sqlite_read_only(tmp_path: pathlib.Path):
    db = tmp_path / "statev2.sqlite"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE orchestration_v2_projection_threads (
            thread_id TEXT, title TEXT, created_at TEXT, updated_at TEXT,
            archived_at TEXT, deleted_at TEXT, provider_instance_id TEXT, default_provider TEXT
        );
        CREATE TABLE orchestration_v2_projection_runs (
            thread_id TEXT, run_id TEXT, ordinal INT, provider TEXT,
            provider_instance_id TEXT, status TEXT, completed_at TEXT, payload_json TEXT
        );
        CREATE TABLE orchestration_v2_projection_turn_items (
            thread_id TEXT, run_id TEXT, ordinal INT, type TEXT, status TEXT, payload_json TEXT
        );
        INSERT INTO orchestration_v2_projection_threads VALUES
            ('excl', 'Captain', '2026-12-26T00:00:00Z', '2026-12-26T02:00:00Z', NULL, NULL, 'pi', 'pi'),
            ('t-ok', 'Worker', '2026-12-26T00:00:00Z', '2026-12-26T01:00:00Z', NULL, NULL, 'pi', 'pi'),
            ('t-agy', 'AgyClaude', '2026-12-26T00:00:00Z', '2026-12-26T01:30:00Z', NULL, NULL, 'antigravity', 'antigravity'),
            ('m-1', '💬 Inbox', '2026-12-26T00:00:00Z', '2026-12-26T01:00:00Z', NULL, NULL, 'mirage', 'mirage');
        INSERT INTO orchestration_v2_projection_runs VALUES
            ('excl', 'r0', 1, 'pi', 'pi', 'running', NULL, '{"modelSelection":{"model":"google/gemini-helium"}}'),
            ('t-ok', 'r1', 1, 'pi', 'pi', 'completed', '2026-12-26T01:00:00Z', '{"modelSelection":{"model":"google/gemini-4-neon"}}'),
            ('t-agy', 'r3', 1, 'antigravity', 'antigravity', 'running', NULL, '{"modelSelection":{"model":"claude-opus-5-5"}}');
        INSERT INTO orchestration_v2_projection_turn_items VALUES
            ('t-ok', 'r1', 1, 'system_notice', 'done', '{"text":"429 quota exceeded"}'),
            ('m-1', 'r2', 0, 'user_message', 'done', '{"text":"hi there"}');
        """
    )
    con.commit()
    con.close()

    cfg = {
        "excludeThreadIds": ["excl"],
        "inboxProviders": ["mirage"],
        "inboxPrefixes": ["💬", "🩺"],
    }
    res = FM.scan_host(
        {
            "name": "local",
            "type": "local",
            "dbPath": str(db),
            "googleSessionsDir": str(tmp_path / "no-sessions"),
        },
        cfg,
        scan_google=True,
    )
    by_id = {t["threadId"]: t for t in res["threads"]}
    assert set(by_id.keys()) == {"t-ok", "t-agy"}
    assert by_id["t-ok"]["model"] == "google/gemini-4-neon"
    assert by_id["t-ok"]["alerts"][0].startswith("quota_msg:")
    assert by_id["t-agy"]["model"] == "claude-opus-5-5"
    assert FM._thread_pool(by_id["t-agy"]["provider"], by_id["t-agy"]["model"]) == "agy_claude"
    assert [m["threadId"] for m in res["mirageInboxRaw"]] == ["m-1"]
    assert res["googleSummary"]["reqs"] == 0


# --- render-status-html ---


def test_render_html_empty_and_full_and_xss(tmp_path: pathlib.Path):
    empty = RH.render_html({}, now=datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc))
    assert "<!doctype html>" in empty.lower()
    assert 'name="viewport"' in empty
    assert "@media(max-width:640px)" in empty
    assert "No workers run now." in empty
    assert "No new messages or consults." in empty

    # Ensure XSS payloads in every dynamic field are escaped or rejected.
    xss_title = '<script>alert("t")</script>'
    xss_note = "Check <img src=x onerror=alert(1)> PR #42"
    queue_md = (
        "## Bold Goals\n"
        "| # | Project | Host | State | Thread |\n"
        "| - | - | - | - | - |\n"
        "| 1 | demo-app | local | pr-open: ready-to-merge, PR #12 | t1 |\n"
        '| 2 | bad"repo | local | <script>:oops | t2 |\n'
    )
    monitor = {
        "hosts": {
            "local": {
                "threads": [
                    {
                        "title": xss_title,
                        "provider": "pi",
                        "status": "running",
                    }
                ]
            }
        },
        "pools": {
            "claude": {
                "healthy": True,
                "five_hour": 55,
                "weekly": 60,
                "five_hour_min_to_reset": 120,
            },
            "codex": {
                "healthy": True,
                "five_hour": 70,
                "weekly": 65,
                "five_hour_min_to_reset": 180,
            },
            "agy_gemini": {
                "healthy": False,
                "five_hour": 14,
                "weekly": 14,
                "weekly_min_to_reset": 300,
            },
            "agy_claude": {
                "healthy": False,
                "five_hour": 9,
                "weekly": 9,
                "five_hour_min_to_reset": 60,
            },
            "google": {
                "healthy": True,
                "pct": 62,
                "spent_usd": 18.5,
                "day_usd": 100.0,
                "cache_pct": 93.1,
                "model_cooldowns": {"gemini-4-neon": {"minutes_to_reset": 1340}},
                "models": {
                    "gemini-4-neon": {"healthy": False},
                    "gemini-helium": {"healthy": True},
                },
            },
        },
        "mirageInbox": {
            "trackedCount": 5,
            "newConsults": [{"title": "<b>c</b>", "preview": "<script>x</script>"}],
        },
        "stopLimitBreaches": [{"title": xss_title, "pool": "agy_gemini"}],
        "routing": {
            "local": {
                "easy_code": [{"pool": "google", "model": "google/gemini-helium"}],
                "hard_code": [{"pool": "claude", "model": "claude-opus-5-6"}],
                "review": [{"pool": "codex", "model": "gpt-6.2-sol"}],
                "audit": [],
            }
        },
    }
    full = RH.render_html(
        monitor,
        note=xss_note,
        queue_md=queue_md,
        repo_owner="example-owner",
        tz_name="UTC",
        tracked_items=[{"work": "Extra", "state": "pr-open: PR #9", "repo": "dots"}],
        extra_links=[
            {"label": "Safe", "url": "https://example.invalid/report"},
            {"label": "Bad", "url": "javascript:alert(1)"},
        ],
        now=datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc),
    )
    assert "<script>" not in full
    assert "<img src=x" not in full
    assert "javascript:alert(1)" not in full
    assert "&lt;script&gt;alert(&quot;t&quot;)&lt;/script&gt;" in full
    assert "https://github.com/example-owner/demo-app/pull/12" in full
    assert "Takes new work (partial)" in full
    assert "4-neon used up (22h)" in full
    assert "$18.50 of $100 spent today" in full
    assert "https://example.invalid/report" in full

    # CLI writes output HTML and cache JSON.
    mon_path = tmp_path / "mon.json"
    out_path = tmp_path / "out.html"
    cache_path = tmp_path / "cache.json"
    mon_path.write_text(json.dumps(monitor), encoding="utf-8")
    rc = RH.main(
        [
            "--monitor-json",
            str(mon_path),
            "--output",
            str(out_path),
            "--cache",
            str(cache_path),
            "--repo-owner",
            "example-owner",
        ]
    )
    assert rc == 0
    assert out_path.is_file()
    assert cache_path.is_file()


def test_render_html_all_sections_visible_on_open():
    queue_md = (
        "## Bold Goals\n"
        "| # | Project | Host | State | Thread |\n"
        "| - | - | - | - | - |\n"
        "| 1 | alpha | host_a | pr-open [fixes-queued]: PR #11 (draft). Fix bug. | t1 |\n"
        "| 2 | beta | host_a | pr-open [ready-for-recheck]: PR #12. Recheck. | t2 |\n"
        "| 3 | gamma | host_b | pr-open: PR #13. First review. | t3 |\n"
        "| 4 | delta | host_b | pr-open [hold]: PR #14. Waiting. | t4 |\n"
        "| 5 | epsilon | host_a | paused: Next sprint. | t5 |\n"
        "| 6 | zeta | host_b | merged: PR #15, not deployed. | t6 |\n"
        "| 7 | eta | host_a | done: Shipped. | t7 |\n"
        "| 8 | theta | host_a | pr-open: ready-to-merge, PR #16. | t8 |\n"
    )
    monitor = {
        "pools": {
            "codex": {
                "healthy": False,
                "five_hour": 25,
                "weekly": 50,
                "five_hour_min_to_reset": 40,
            },
            "claude": {
                "healthy": False,
                "five_hour": 8,
                "weekly": 45,
                "five_hour_min_to_reset": 90,
            },
            "agy_gemini": {
                "healthy": False,
                "five_hour": 15,
                "weekly": 15,
                "weekly_min_to_reset": 300,
            },
            "agy_claude": {
                "healthy": False,
                "five_hour": 20,
                "weekly": 20,
                "five_hour_min_to_reset": 120,
            },
            "google": {
                "healthy": False,
                "pct": 4,
                "spent_usd": 96.0,
                "day_usd": 100.0,
                "min_to_reset": 200,
                "blocked_models": {"gemini-4-neon": "2026-12-27T08:00:00+00:00"},
            },
        },
        "routing": {
            "host_a": {"easy_code": [{"pool": "google", "model": "google/gemini-helium"}]}
        },
    }
    page = RH.render_html(
        monitor,
        queue_md=queue_md,
        repo_owner="example-owner",
        tz_name="UTC",
        now=datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc),
    )
    # Every section is rendered directly open with no <details> wrappers.
    assert "<details" not in page
    assert "<summary" not in page
    for heading in (
        "Ready to merge",
        "Merged, not live",
        "Quota left",
        "Fixes to make",
        "Fixed, review checks again",
        "Waiting for the first review",
        "On hold",
        "Paused or not started",
        "Finished",
        "Next model for each task",
    ):
        assert heading in page
    assert "All quotas are at their stop limits. They reset in this order:" in page
    assert "4-neon used up until Sun 08:00" in page
    assert "<p>, not deployed" not in page


# --- thread-usage ---


def test_thread_usage_parsing_dedupe_and_merge(tmp_path: pathlib.Path):
    sessions = tmp_path / "projects" / "p1"
    sessions.mkdir(parents=True)
    log_file = sessions / "session.jsonl"
    lines = [
        "not valid json",
        json.dumps(
            {
                "timestamp": "2026-12-25T10:00:00Z",
                "cwd": "/x/worktrees/old-branch",
                "message": {
                    "id": "m-old",
                    "model": "claude-sonnet-5-6",
                    "usage": {"input_tokens": 999},
                },
            }
        ),
        json.dumps(
            {
                "timestamp": "2026-12-26T01:00:00Z",
                "cwd": "/x/worktrees/feat-a",
                "message": {
                    "id": "m1",
                    "model": "claude-opus-5-6",
                    "usage": {
                        "input_tokens": 1000,
                        "cache_creation_input_tokens": 2000,
                        "cache_read_input_tokens": 5000,
                        "output_tokens": 400,
                    },
                },
            }
        ),
        # Duplicate message.id in same file should be counted once.
        json.dumps(
            {
                "timestamp": "2026-12-26T01:00:01Z",
                "cwd": "/x/worktrees/feat-a",
                "message": {
                    "id": "m1",
                    "model": "claude-opus-5-6",
                    "usage": {
                        "input_tokens": 1000,
                        "cache_creation_input_tokens": 2000,
                        "cache_read_input_tokens": 5000,
                        "output_tokens": 400,
                    },
                },
            }
        ),
        # Message without id should NOT be collapsed with another id-less message.
        json.dumps(
            {
                "timestamp": "2026-12-26T02:00:00Z",
                "cwd": "/x/worktrees/feat-b",
                "message": {
                    "model": "claude-haiku-5-5",
                    "usage": {"input_tokens": 500, "output_tokens": 50},
                },
            }
        ),
        json.dumps(
            {
                "timestamp": "2026-12-26T02:01:00Z",
                "cwd": "/x/worktrees/feat-b",
                "message": {
                    "model": "claude-haiku-5-5",
                    "usage": {"input_tokens": 500, "output_tokens": 50},
                },
            }
        ),
        # Offset timestamp 01:30+02:00 == 23:30Z (before since 00:00Z).
        json.dumps(
            {
                "timestamp": "2026-12-26T01:30:00+02:00",
                "cwd": "/x/worktrees/tz-old",
                "message": {
                    "id": "m-tz",
                    "model": "claude-opus-5-6",
                    "usage": {"input_tokens": 500000},
                },
            }
        ),
        # Mixed Haiku + Opus in the same folder should be priced per model.
        json.dumps(
            {
                "timestamp": "2026-12-26T03:00:00Z",
                "cwd": "/x/worktrees/feat-b",
                "message": {
                    "id": "m-opus",
                    "model": "claude-opus-5-6",
                    "usage": {"output_tokens": 100000},
                },
            }
        ),
    ]
    log_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # scan_local_sessions runs in-process (no subprocess spawn).
    with patch.object(TU.subprocess, "run", side_effect=AssertionError("must not spawn")):
        rows = TU.scan_local_sessions(tmp_path / "projects", since="2026-12-26T00:00Z")

    assert set(rows.keys()) == {
        "feat-a\x00claude-opus-5-6",
        "feat-b\x00claude-haiku-5-5",
        "feat-b\x00claude-opus-5-6",
    }
    assert rows["feat-a\x00claude-opus-5-6"][0] == 1
    assert rows["feat-a\x00claude-opus-5-6"][1] == 1000
    assert rows["feat-b\x00claude-haiku-5-5"][0] == 2
    assert rows["feat-b\x00claude-haiku-5-5"][1] == 1000
    assert rows["feat-b\x00claude-opus-5-6"][4] == 100000

    TU.merge_rows(
        rows,
        {"feat-c\x00claude-sonnet-5-6": [3, 100, 0, 0, 100, "feat-c", "claude-sonnet-5-6"]},
        prefix="remote",
    )
    summary = TU.summarize_rows(rows)
    assert summary[0]["folder"] == "feat-b"
    assert summary[0]["model"] == "claude-opus-5-6"
    assert summary[0]["est_usd"] == 2.5
    assert any(item["folder"] == "remote:feat-c" for item in summary)

    table = TU.format_table(summary)
    assert "est$" in table
    assert "feat-a" in table
    assert "remote:feat-c" in table

    with pytest.raises(ValueError):
        TU.scan_local_sessions(tmp_path / "projects", since="not-a-timestamp")

    with patch.object(TU, "scan_remote_sessions", return_value={}):
        assert (
            TU.main(["2026-12-26T00:00", "--sessions-dir", str(tmp_path / "projects"), "--json"])
            == 0
        )
