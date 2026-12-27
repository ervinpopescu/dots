"""Quota polling, Google 429 aggregation, and pool threshold evaluation."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime

from .config import Config, Limits, has_non_finite, reject_non_finite
from .scan import bare_model, num_int, number, opt_num, parse_iso_utc


@dataclass(frozen=True)
class PoolSpec:
    source: str
    five_hour_key: str
    weekly_key: str
    five_hour_stop: int
    weekly_stop: int
    max_concurrent: int
    five_hour_start: int | None = None
    no_floor_minutes: int | None = None
    expiring_min_left: int | None = None
    single_thread_only: bool = False


POOL_SPECS: dict[str, PoolSpec] = {
    # Claude and Codex drop the 5-hour floor in the last 30 minutes before reset.
    "claude": PoolSpec("claude", "five_hour", "seven_day", 10, 20, 1, 15, 30),
    "codex": PoolSpec("codex", "five_hour", "weekly", 10, 20, 2, 15, 30),
    "agy_gemini": PoolSpec("agy", "gemini_5h", "gemini_weekly", 20, 20, 2, expiring_min_left=25),
    "agy_claude": PoolSpec(
        "agy", "claude_gpt_5h", "claude_gpt_weekly", 10, 2, 1, single_thread_only=True
    ),
}

DEFAULT_LIMITS = Limits()


def _minutes_until(iso_ts: str, now: datetime) -> int | None:
    dt = parse_iso_utc(iso_ts)
    if dt is None:
        return None
    secs = (dt - now).total_seconds()
    return int(secs // 60) if secs > 0 else None


def quota_usable(pool_data: object, *, now: datetime, max_age_seconds: int) -> bool:
    """Return True only for fresh, finite, error-free quota data with exit code 0."""
    if not isinstance(pool_data, dict) or pool_data.get("error") or pool_data.get("stale"):
        return False
    exit_code = pool_data.get("exitCode", 0)
    if exit_code != 0 or type(exit_code) is bool or has_non_finite(pool_data):
        return False
    measured_raw = pool_data.get("measuredAt")
    if measured_raw is not None:
        measured_dt = parse_iso_utc(measured_raw)
        if measured_dt is None or (now - measured_dt).total_seconds() > max_age_seconds:
            return False
    return True


def has_google_key(auth_path: pathlib.Path | None = None, env: dict | None = None) -> bool:
    if ((os.environ if env is None else env).get("GEMINI_API_KEY") or "").strip():
        return True
    path = auth_path or pathlib.Path.home() / ".pi/agent/auth.json"
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    entry = data.get("google") if isinstance(data, dict) else None
    if isinstance(entry, str):
        return bool(entry.strip())
    return isinstance(entry, dict) and bool(
        (entry.get("key") or entry.get("api_key") or "").strip()
    )


def _better_429(prev: dict | None, cand: dict) -> bool:
    return (
        prev is None
        or cand["cooldown_until_ts"] > prev["cooldown_until_ts"]
        or (cand["cooldown_until_ts"] == prev["cooldown_until_ts"] and cand["ts"] >= prev["ts"])
    )


def aggregate_google_quota(
    summaries: list[dict],
    auth_path: pathlib.Path | None = None,
    *,
    limits: Limits = DEFAULT_LIMITS,
    spent_by_host: dict[str, float | None] | None = None,
    env: dict | None = None,
    now: datetime | None = None,
) -> dict:
    """Merge per-host Google session summaries into budget, cache hit, and per-model 429s."""
    now_ts = (now or datetime.now(UTC)).timestamp()
    key_ok = has_google_key(auth_path=auth_path, env=env)
    spend_complete = (
        True
        if spent_by_host is None
        else (bool(spent_by_host) and all(v is not None for v in spent_by_host.values()))
    )
    reqs, spent, cache_read, prompt_tokens = 0, 0.0, 0.0, 0.0
    parsed_429s: list[dict] = []
    latest_ok: dict[str, float] = {}

    for s in summaries:
        reqs += int(number(s.get("reqs")))
        spent += number(s.get("spent"))
        cache_read += number(s.get("cacheRead"))
        prompt_tokens += number(s.get("promptTokens"))
        for model, ts_val in (s.get("latestOkByModel") or {}).items():
            m, t = bare_model(str(model)), number(ts_val)
            if m and t > latest_ok.get(m, 0.0):
                latest_ok[m] = t
        for rec in s.get("errors") or ():
            ts_val, until_val = opt_num(rec.get("ts")), opt_num(rec.get("cooldown_until_ts"))
            if ts_val is not None and until_val is not None:
                parsed_429s.append(
                    {
                        **rec,
                        "model": bare_model(rec.get("model")) or None,
                        "is_daily": bool(rec.get("is_daily")),
                        "ts": ts_val,
                        "cooldown_until_ts": until_val,
                    }
                )

    best_by_model: dict[str, dict] = {}
    unscoped: dict | None = None
    for cd in parsed_429s:
        if cd["cooldown_until_ts"] <= now_ts:
            continue
        if cm := cd["model"]:
            if latest_ok.get(cm, 0.0) <= cd["ts"] and _better_429(best_by_model.get(cm), cd):
                best_by_model[cm] = cd
        elif _better_429(unscoped, cd):
            unscoped = cd

    cooldowns = {
        m: {
            "cooldown_until": cd["cooldown_until"],
            "minutes_to_reset": max(0, int((cd["cooldown_until_ts"] - now_ts) // 60)),
            "quota_id": cd["quota_id"],
            "quota_value": cd["quota_value"],
            "is_daily": cd["is_daily"],
            "last_429_at": cd["last_429_at"],
        }
        for m, cd in sorted(best_by_model.items())
    }
    daily, rpd = limits.google_daily_usd, limits.google_rpd
    if daily <= 0:
        budget_pct = 0
    else:
        caps = [max(0.0, (1.0 - spent / daily) * 100.0)] + (
            [max(0.0, (1.0 - reqs / rpd) * 100.0)] if rpd > 0 else []
        )
        budget_pct = max(0, min(100, int(min(caps))))

    start_ok = (
        daily > 0
        and spend_complete
        and spent < limits.google_start_usd
        and (rpd <= 0 or reqs < rpd)
    )
    models: dict[str, dict] = {}
    for m in sorted(set(limits.google_models) | set(cooldowns)):
        cd = cooldowns.get(m)
        blocked = bool(unscoped) or cd is not None
        entry: dict = {
            "healthy": bool(key_ok) and not blocked and start_ok,
            "blocked": blocked,
            "pct": None if not key_ok else (0 if blocked else budget_pct),
        }
        if cd is not None:
            entry.update(cd)
        elif unscoped is not None:
            entry.update(
                {
                    "cooldown_until": unscoped["cooldown_until"],
                    "minutes_to_reset": max(
                        0, int((unscoped["cooldown_until_ts"] - now_ts) // 60)
                    ),
                    "is_daily": unscoped["is_daily"],
                    "unscoped": True,
                }
            )
        models[m] = entry

    return {
        "key_ok": key_ok,
        "pct": None if not key_ok else (0 if unscoped else budget_pct),
        "budget_pct": budget_pct if key_ok else None,
        "reqs": reqs,
        "spent_usd": round(spent, 2),
        "day_usd": round(daily, 2),
        "start_usd": round(limits.google_start_usd, 2),
        "stop_usd": round(limits.google_stop_usd, 2),
        "spent_by_host": dict(spent_by_host) if spent_by_host is not None else None,
        "spend_complete": spend_complete,
        "cache_pct": round(100.0 * cache_read / prompt_tokens, 1) if prompt_tokens else None,
        "recent_429": bool(unscoped) or bool(cooldowns),
        "unscoped_429": bool(unscoped),
        "model_cooldowns": cooldowns,
        "models": models,
        "healthy_models": [m for m, info in models.items() if info["healthy"]],
    }


def _parse_provider(p: dict, measured_at: str, now_dt: datetime) -> dict:
    windows, resets, minutes = {}, {}, {}
    for w in p.get("windows") or ():
        if isinstance(w, dict) and w.get("id"):
            wid = w["id"]
            windows[wid] = num_int(w.get("percentRemaining"))
            if isinstance(w.get("resetsAt"), str) and w["resetsAt"]:
                resets[wid] = w["resetsAt"]
                if (mins := _minutes_until(w["resetsAt"], now_dt)) is not None:
                    minutes[wid] = mins
    state = p.get("state") if isinstance(p.get("state"), dict) else {}
    return {
        "stale": bool(state.get("stale")),
        "error": state.get("error"),
        "exitCode": 0,
        "measuredAt": state.get("measuredAt") or p.get("measuredAt") or measured_at,
        "windows": windows,
        "resetsAt": resets,
        "minutesToReset": minutes,
    }


def read_quota(
    cfg: Config,
    *,
    google_summaries: list[dict],
    spent_by_host: dict[str, float | None] | None = None,
    now: datetime | None = None,
) -> dict:
    now_dt = now or datetime.now(UTC)
    measured_at = now_dt.isoformat().replace("+00:00", "Z")
    google = aggregate_google_quota(
        google_summaries,
        auth_path=cfg.google_auth_path,
        limits=cfg.limits,
        spent_by_host=spent_by_host,
        now=now_dt,
    )
    google.setdefault("measuredAt", measured_at)

    def _err(msg: str, code: int = 0) -> dict:
        return {"error": msg, "exitCode": code, "measuredAt": measured_at, "google": google}

    if not (qa := shutil.which("quota-axi")):
        return _err("quota-axi not found on PATH", 1)
    try:
        proc = subprocess.run(
            [qa, "--json"],
            cwd=tempfile.gettempdir(),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return _err(str(exc), 1)
    if proc.returncode != 0:
        return _err(proc.stderr.strip() or f"quota-axi exit {proc.returncode}", proc.returncode)
    raw = proc.stdout.strip()
    if raw.startswith("["):
        return _err("invalid quota-axi json: expected object")
    if (idx := raw.find("{")) < 0:
        return _err(proc.stderr.strip() or "no json")
    try:
        data = json.loads(raw[idx:], parse_constant=reject_non_finite)
    except ValueError as exc:
        return _err(f"invalid quota-axi json: {exc}")
    if not isinstance(data, dict):
        return _err("invalid quota-axi json: expected object")
    out: dict = {"exitCode": 0, "measuredAt": measured_at}
    for p in data.get("providers") or ():
        if isinstance(p, dict) and p.get("provider") in ("claude", "codex", "agy"):
            out[p["provider"]] = _parse_provider(p, measured_at, now_dt)
    out["google"] = google
    return out


def _pool_source(quota: dict, name: str) -> dict:
    raw = quota.get(name) if isinstance(quota.get(name), dict) else {}
    if name == "google":
        return raw
    return {
        **raw,
        "error": raw.get("error") or quota.get("error"),
        "exitCode": raw.get("exitCode", quota.get("exitCode", 0)),
        "measuredAt": raw.get("measuredAt") or quota.get("measuredAt"),
    }


def _eval_window_pool(spec: PoolSpec, src: dict, now_dt: datetime, limits: Limits) -> dict:
    usable = quota_usable(src, now=now_dt, max_age_seconds=limits.max_quota_age_seconds)
    win, mins = src.get("windows") or {}, src.get("minutesToReset") or {}
    five_h, wk = num_int(win.get(spec.five_hour_key)), num_int(win.get(spec.weekly_key))
    min_5h, min_wk = num_int(mins.get(spec.five_hour_key)), num_int(mins.get(spec.weekly_key))
    if spec.five_hour_start is not None and spec.no_floor_minutes is not None:
        last_min = usable and min_5h is not None and min_5h <= spec.no_floor_minutes
        wk_ok = wk is not None and wk > spec.weekly_stop
        continue_ok = (
            usable and wk_ok and five_h is not None and (five_h > spec.five_hour_stop or last_min)
        )
        healthy = (
            usable
            and wk_ok
            and five_h is not None
            and (five_h >= spec.five_hour_start or (last_min and five_h > 3))
        )
        stop_limit = {
            "five_hour": 0 if last_min else spec.five_hour_stop,
            "weekly": spec.weekly_stop,
            "start_five_hour": 3 if last_min else spec.five_hour_start,
        }
    else:
        healthy = (
            usable
            and five_h is not None
            and five_h > spec.five_hour_stop
            and wk is not None
            and wk > spec.weekly_stop
        )
        continue_ok, stop_limit = healthy, {
            "five_hour": spec.five_hour_stop,
            "weekly": spec.weekly_stop,
        }
    ef = spec.expiring_min_left
    expiring = (
        usable
        and healthy
        and min_5h is not None
        and min_5h <= limits.expiring_5h_minutes
        and (ef is None or (five_h is not None and five_h >= ef and wk is not None and wk >= ef))
    )
    out: dict = {
        "usable": usable,
        "healthy": healthy,
        "continue_ok": continue_ok,
        "five_hour": five_h,
        "weekly": wk,
        "stop_limit": stop_limit,
        "five_hour_min_to_reset": min_5h,
        "weekly_min_to_reset": min_wk,
        "expiring_5h": expiring,
        "max_concurrent": spec.max_concurrent,
    }
    if spec.single_thread_only:
        out["single_thread_only"] = True
    out.update({"stale": bool(src.get("stale")), "measuredAt": src.get("measuredAt")})
    return out


def _eval_google_pool(g: dict, now_dt: datetime, limits: Limits) -> dict:
    usable = quota_usable(g, now=now_dt, max_age_seconds=limits.max_quota_age_seconds)
    daily, key_ok, unscoped = (
        limits.google_daily_usd,
        bool(g.get("key_ok")),
        bool(g.get("unscoped_429")),
    )
    models, cooldowns = g.get("models") or {}, g.get("model_cooldowns") or {}
    budget_pct = (
        0
        if daily <= 0
        else (
            num_int(g.get("budget_pct"))
            if num_int(g.get("budget_pct")) is not None
            else num_int(g.get("pct"))
        )
    )
    spent, spend_complete = number(g.get("spent_usd")), bool(g.get("spend_complete", True))
    rpd_ok = daily > 0 and (budget_pct is None or budget_pct > 0)
    any_ok = any(not info.get("blocked") for info in models.values()) if models else True
    healthy = (
        usable
        and key_ok
        and spend_complete
        and not unscoped
        and spent < limits.google_start_usd
        and rpd_ok
        and any_ok
    )
    continue_ok = usable and key_ok and not unscoped and spent < limits.google_stop_usd and rpd_ok
    healthy_models = (
        [m for m, info in sorted(models.items()) if info.get("healthy")]
        if models
        else list(g.get("healthy_models") or ())
    )
    return {
        "usable": usable,
        "healthy": healthy,
        "continue_ok": continue_ok,
        "key_ok": key_ok,
        "pct": 0 if (key_ok and unscoped) else budget_pct,
        "budget_pct": budget_pct,
        "reqs": g.get("reqs", 0),
        "spent_usd": round(spent, 2),
        "day_usd": round(daily, 2),
        "start_usd": round(limits.google_start_usd, 2),
        "stop_usd": round(limits.google_stop_usd, 2),
        "host_start_usd": round(limits.google_host_start_usd, 2),
        "host_stop_usd": round(limits.google_host_stop_usd, 2),
        "spent_by_host": g.get("spent_by_host"),
        "spend_complete": spend_complete,
        "cache_pct": g.get("cache_pct"),
        "recent_429": bool(g.get("recent_429")) or bool(cooldowns) or unscoped,
        "unscoped_429": unscoped,
        "model_cooldowns": cooldowns,
        "models": models,
        "healthy_models": healthy_models,
        "stop_limit": {
            "pct": max(0, int(100 - 100 * limits.google_stop_usd / daily)) if daily > 0 else 0
        },
        "min_to_reset": 24 * 60 - (now_dt.hour * 60 + now_dt.minute),
        "expiring_5h": False,
        "max_concurrent": 3,
        "stale": bool(g.get("stale")),
        "measuredAt": g.get("measuredAt"),
    }


def evaluate_pools(
    quota: dict, *, limits: Limits = DEFAULT_LIMITS, now: datetime | None = None
) -> dict:
    now_dt = now or datetime.now(UTC)
    pools = {
        name: _eval_window_pool(spec, _pool_source(quota, spec.source), now_dt, limits)
        for name, spec in POOL_SPECS.items()
    }
    pools["google"] = _eval_google_pool(_pool_source(quota, "google"), now_dt, limits)
    return pools
