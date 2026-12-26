#!/usr/bin/env python3
"""Read-only fleet monitor and dynamic 5-pool quota router for T3 threads.

Detects:
- Active running/queued threads across configured local and SSH hosts
- Failed or interrupted latest runs
- Quota/429/rate-limit/timeout errors in any latest run (even if completed)
- Live quota across all 5 pools (claude, codex, agy_gemini, agy_claude, google)
- Per-model Google Pi 429 cooldowns and daily RPD resets (e.g. neon vs helium)
- Expiring 5-hour windows (<= 90 min to reset) and pool stop-limit breaches
- Dynamic ranked model candidates per (host, task_class)
- Read-only inbox thread diffs for configured inbox providers

Configuration is optional and loaded from --config, $CPTN_FLEET_CONFIG, or
$XDG_CONFIG_HOME/cptn-fleet/config.json.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

EXPIRING_5H_MINUTES = 90
# Claude: unused 5-hour quota is lost at reset, so the floor is low and drops
# in the last 30 minutes before reset.
CLAUDE_5H_STOP = 10
CLAUDE_5H_START = 15
CLAUDE_5H_NO_FLOOR_MINUTES = 30
CLAUDE_WEEKLY_STOP = 40
# Codex: keep 5-hour headroom for reviews before starting new coding work.
CODEX_5H_STOP = 30
CODEX_5H_START = 40
CODEX_5H_EXPIRING_START = 35
CODEX_WEEKLY_STOP = 30
# Paid Google: combined daily budget across hosts, plus per-host limits so
# a running worker can commit and push before a single-host hard cap stops it.
DEFAULT_GOOGLE_DAILY_USD = 100.0
DEFAULT_GOOGLE_START_USD = 88.0
DEFAULT_GOOGLE_STOP_USD = 95.0
DEFAULT_GOOGLE_HOST_START_USD = 40.0
DEFAULT_GOOGLE_HOST_STOP_USD = 46.0
DEFAULT_GOOGLE_RPD = 10000
DEFAULT_GOOGLE_MODELS = ("gemini-4-neon", "gemini-helium")
DEFAULT_429_COOLDOWN_SECS = 600
COOLDOWN_LOOKBACK_HOURS = 36

DURATION_PART_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)(?![A-Za-z])", re.IGNORECASE)
RETRY_IN_RE = re.compile(
    r"retry\s+in\s+((?:\d+(?:\.\d+)?(?:ms|h|m|s)\s*)+)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
MODEL_TEXT_RE = re.compile(r"\bmodel:\s*([A-Za-z0-9._/-]+)", re.IGNORECASE)
QUOTA_ID_TEXT_RE = re.compile(r"\bquotaId[\"']?\s*[:=]\s*[\"']?([A-Za-z0-9._-]+)")
QUOTA_VAL_TEXT_RE = re.compile(r"\blimit:\s*(\d+)\b", re.IGNORECASE)

DEFAULT_INBOX_PROVIDERS = ("mirage",)
DEFAULT_INBOX_PREFIXES = ("💬", "🩺")

REMOTE_SCRIPT_TEMPLATE = r"""
import datetime, json, pathlib, re, sqlite3
CFG = __CFG_JSON__
QUOTA_RE = re.compile(
    r"(usage limit|5-hour|third-party usage|429|resource_exhausted|rate[ -]?limit|"
    r"quota.*(reached|exceeded|exhausted)|acp turn exceeded|timed out|deadline)",
    re.IGNORECASE,
)
def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0
def _bare(m):
    s = str(m or "").strip()
    if "/" in s:
        s = s.split("/", 1)[1]
    return s.split(":", 1)[0].strip()
def _scan_google(sessions_dir, day_start_iso, cache_cutoff_iso, cooldown_cutoff_iso):
    root = pathlib.Path(sessions_dir).expanduser() if sessions_dir else (pathlib.Path.home() / ".pi/agent/sessions")
    if not root.is_dir():
        return {"reqs": 0, "spent": 0.0, "cacheRead": 0.0, "promptTokens": 0.0, "latestOkByModel": {}, "errors": []}
    day_start = datetime.datetime.fromisoformat(day_start_iso.replace("Z", "+00:00"))
    cache_cutoff = datetime.datetime.fromisoformat(cache_cutoff_iso.replace("Z", "+00:00"))
    cooldown_cutoff = datetime.datetime.fromisoformat(cooldown_cutoff_iso.replace("Z", "+00:00"))
    mtime_floor = min(day_start.timestamp(), cache_cutoff.timestamp(), cooldown_cutoff.timestamp())
    reqs = 0
    spent = 0.0
    cache_read = 0.0
    prompt_tokens = 0.0
    latest_ok = {}
    latest_err = {}
    for path in root.rglob("*.jsonl"):
        try:
            if path.stat().st_mtime < mtime_floor:
                continue
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if '"google"' not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    if obj.get("type") != "message":
                        continue
                    msg = obj.get("message") or {}
                    if msg.get("role") != "assistant" or msg.get("provider") != "google":
                        continue
                    ts_raw = obj.get("timestamp")
                    if not isinstance(ts_raw, str) or not ts_raw:
                        continue
                    try:
                        ts = datetime.datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
                    except ValueError:
                        continue
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=datetime.timezone.utc)
                    ts_sec = ts.timestamp()
                    m = _bare(msg.get("model"))
                    usage = msg.get("usage") or {}
                    if ts >= day_start:
                        reqs += 1
                        cost = (usage.get("cost") or {}).get("total")
                        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                            spent += float(cost)
                    reason = str(msg.get("stopReason") or "")
                    if reason == "error":
                        if ts >= cooldown_cutoff:
                            err = str(msg.get("errorMessage") or "")
                            upper = err.upper()
                            if "429" in err or "RESOURCE_EXHAUSTED" in upper or "RATE LIMIT" in upper or "QUOTA EXCEEDED" in upper:
                                prev = latest_err.get(m)
                                if prev is None or ts_sec >= prev[0]:
                                    latest_err[m] = (ts_sec, ts.isoformat().replace("+00:00", "Z"), m, err[:2500])
                    elif reason != "aborted":
                        ok = reason in ("stop", "toolUse", "length") or any(_num(usage.get(k)) > 0 for k in ("input", "output", "cacheRead", "cacheWrite"))
                        if ok and m and ts_sec > latest_ok.get(m, 0.0):
                            latest_ok[m] = ts_sec
                        if ts >= cache_cutoff:
                            cache_read += _num(usage.get("cacheRead"))
                            prompt_tokens += sum(_num(usage.get(k)) for k in ("input", "cacheRead", "cacheWrite"))
        except OSError:
            continue
    errors = [{"ts": t_iso, "model": mod, "errorMessage": emsg} for _, t_iso, mod, emsg in latest_err.values()]
    return {"reqs": reqs, "spent": spent, "cacheRead": cache_read, "promptTokens": prompt_tokens, "latestOkByModel": latest_ok, "errors": errors}

out = []
inbox = []
result = {"threads": out, "mirageInboxRaw": inbox}
db = pathlib.Path(CFG["dbPath"]).expanduser() if CFG.get("dbPath") else (pathlib.Path.home() / ".t3/userdata/statev2.sqlite")
if not db.exists():
    result["error"] = "statev2.sqlite not found"
else:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    exclude_ids = set(CFG.get("excludeThreadIds") or [])
    rows = con.execute('''
        WITH latest_runs AS (
            SELECT r.*, ROW_NUMBER() OVER (PARTITION BY r.thread_id ORDER BY r.ordinal DESC) AS rn
            FROM orchestration_v2_projection_runs r
        )
        SELECT t.thread_id, t.title, t.updated_at, r.run_id, r.ordinal, r.provider,
               r.provider_instance_id, r.status AS run_status, r.completed_at, r.payload_json AS run_payload
        FROM orchestration_v2_projection_threads t
        JOIN latest_runs r ON r.thread_id = t.thread_id AND r.rn = 1
        WHERE t.archived_at IS NULL AND t.deleted_at IS NULL
        ORDER BY t.updated_at DESC
        LIMIT 60
    ''').fetchall()
    for row in rows:
        if row["thread_id"] in exclude_ids:
            continue
        run_payload = {}
        try:
            run_payload = json.loads(row["run_payload"] or "{}")
        except ValueError:
            pass
        model_sel = run_payload.get("modelSelection")
        model = (
            (model_sel.get("model") if isinstance(model_sel, dict) else None)
            or run_payload.get("model")
            or run_payload.get("executedModel")
            or ""
        )
        items = con.execute('''
            SELECT type, status, payload_json
            FROM orchestration_v2_projection_turn_items
            WHERE thread_id = ? AND run_id = ?
            ORDER BY ordinal DESC
            LIMIT 8
        ''', (row["thread_id"], row["run_id"])).fetchall()
        hits = []
        for it in items:
            if it["type"] == "error":
                p = {}
                try:
                    p = json.loads(it["payload_json"] or "{}")
                except ValueError:
                    pass
                txt = (p.get("text") or p.get("message") or p.get("title") or str(p))[:220]
                hits.append(f"error:{txt}")
                break
            if it["type"] in ("assistant_message", "system_notice"):
                p = {}
                try:
                    p = json.loads(it["payload_json"] or "{}")
                except ValueError:
                    pass
                txt = str(p.get("text") or p.get("message") or "")
                m = QUOTA_RE.search(txt)
                if m and len(txt) < 400:
                    hits.append(f"quota_msg:{txt.strip()[:220]}")
                    break
        status = row["run_status"]
        if status in ("running", "starting", "preparing", "queued", "failed", "interrupted") or hits:
            out.append({
                "threadId": row["thread_id"],
                "title": row["title"],
                "provider": row["provider_instance_id"] or row["provider"],
                "model": model,
                "runOrdinal": row["ordinal"],
                "status": status,
                "updatedAt": row["updated_at"],
                "alerts": hits,
            })
    providers = list(CFG.get("inboxProviders") or [])
    prefixes = list(CFG.get("inboxPrefixes") or [])
    if providers and prefixes:
        p_marks = ",".join("?" for _ in providers)
        prefix_cond = " OR ".join("t.title LIKE ?" for _ in prefixes)
        sql = f'''
            SELECT t.thread_id, t.title, t.created_at, t.updated_at,
                   (SELECT COUNT(*) FROM orchestration_v2_projection_turn_items i WHERE i.thread_id = t.thread_id) AS item_count,
                   (SELECT COALESCE(MAX(i.ordinal), -1) FROM orchestration_v2_projection_turn_items i WHERE i.thread_id = t.thread_id) AS max_ordinal,
                   (SELECT i.payload_json FROM orchestration_v2_projection_turn_items i WHERE i.thread_id = t.thread_id ORDER BY i.ordinal DESC LIMIT 1) AS last_payload
            FROM orchestration_v2_projection_threads t
            WHERE t.archived_at IS NULL AND t.deleted_at IS NULL
              AND (t.provider_instance_id IN ({p_marks}) OR t.default_provider IN ({p_marks}))
              AND ({prefix_cond})
        '''
        params = providers + providers + [f"{pfx}%" for pfx in prefixes]
        for mr in con.execute(sql, params).fetchall():
            title = mr["title"] or ""
            kind = "gchat" if title.startswith("💬") else ("consult" if "Consult" in title else "case")
            p = {}
            try:
                p = json.loads(mr["last_payload"] or "{}")
            except ValueError:
                pass
            preview = str(p.get("text") or p.get("message") or "").replace("\n", " ").strip()[:180]
            inbox.append({
                "threadId": mr["thread_id"],
                "title": title,
                "kind": kind,
                "createdAt": mr["created_at"],
                "updatedAt": mr["updated_at"],
                "itemCount": mr["item_count"],
                "maxOrdinal": mr["max_ordinal"],
                "lastPreview": preview,
            })
if CFG.get("scanGoogle"):
    result["googleSummary"] = _scan_google(
        CFG.get("googleSessionsDir"),
        CFG["dayStartIso"],
        CFG["cacheCutoffIso"],
        CFG["cooldownCutoffIso"],
    )
print(json.dumps(result))
"""


def _atomic_write_text(path: pathlib.Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def default_config_path() -> pathlib.Path:
    env_cfg = os.environ.get("CPTN_FLEET_CONFIG")
    if env_cfg:
        return pathlib.Path(env_cfg).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME")
    root = pathlib.Path(base) if base else pathlib.Path.home() / ".config"
    return root / "cptn-fleet" / "config.json"


def default_state_dir() -> pathlib.Path:
    env_dir = os.environ.get("CPTN_FLEET_STATE_DIR")
    if env_dir:
        return pathlib.Path(env_dir).expanduser()
    base = os.environ.get("XDG_STATE_HOME")
    root = pathlib.Path(base) if base else pathlib.Path.home() / ".local/state"
    return root / "cptn-fleet"


def load_config(config_path: str | pathlib.Path | None = None) -> dict:
    explicit = config_path is not None
    path = pathlib.Path(config_path).expanduser() if config_path else default_config_path()
    data: dict = {}
    if path.is_file():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError(f"config must be a JSON object: {path}")
        data = loaded
    elif explicit:
        raise FileNotFoundError(f"config file not found: {path}")

    state_dir = (
        pathlib.Path(data["stateDir"]).expanduser()
        if data.get("stateDir")
        else default_state_dir()
    )
    hosts = data.get("hosts")
    if not isinstance(hosts, list) or not hosts:
        hosts = [{"name": "local", "type": "local"}]

    inbox_state = (
        pathlib.Path(data["inboxStatePath"]).expanduser()
        if data.get("inboxStatePath")
        else state_dir / "inbox-state.json"
    )
    if os.environ.get("CPTN_FLEET_INBOX_STATE"):
        inbox_state = pathlib.Path(os.environ["CPTN_FLEET_INBOX_STATE"]).expanduser()

    exclude_env = os.environ.get("CPTN_FLEET_EXCLUDE_THREADS", "")
    exclude_ids = list(data.get("excludeThreadIds") or [])
    if exclude_env.strip():
        exclude_ids.extend(part.strip() for part in exclude_env.split(",") if part.strip())

    def _opt_float(env_key: str, data_key: str) -> float | None:
        raw = os.environ.get(env_key)
        if raw is None or raw == "":
            raw = data.get(data_key)
        return float(raw) if raw not in (None, "") else None

    google_daily = _opt_float("GOOGLE_DAILY_USD", "googleDailyUsd")
    if google_daily is None:
        google_daily = DEFAULT_GOOGLE_DAILY_USD
    google_start = _opt_float("CPTN_FLEET_GOOGLE_START_USD", "googleStartUsd")
    if google_start is None:
        google_start = (
            DEFAULT_GOOGLE_START_USD
            if google_daily == DEFAULT_GOOGLE_DAILY_USD
            else round(google_daily * 0.88, 2)
        )
    google_stop = _opt_float("CPTN_FLEET_GOOGLE_STOP_USD", "googleStopUsd")
    if google_stop is None:
        google_stop = (
            DEFAULT_GOOGLE_STOP_USD
            if google_daily == DEFAULT_GOOGLE_DAILY_USD
            else round(google_daily * 0.95, 2)
        )
    google_host_start = _opt_float("CPTN_FLEET_GOOGLE_HOST_START_USD", "googleHostStartUsd")
    if google_host_start is None:
        google_host_start = DEFAULT_GOOGLE_HOST_START_USD
    google_host_stop = _opt_float("CPTN_FLEET_GOOGLE_HOST_STOP_USD", "googleHostStopUsd")
    if google_host_stop is None:
        google_host_stop = DEFAULT_GOOGLE_HOST_STOP_USD

    return {
        "hosts": hosts,
        "inboxHost": data.get("inboxHost") or "",
        "inboxEnvId": os.environ.get("CPTN_FLEET_INBOX_ENV_ID") or data.get("inboxEnvId") or "",
        "inboxProviders": list(data.get("inboxProviders") or DEFAULT_INBOX_PROVIDERS),
        "inboxPrefixes": list(data.get("inboxPrefixes") or DEFAULT_INBOX_PREFIXES),
        "inboxStatePath": inbox_state,
        "stateDir": state_dir,
        "excludeThreadIds": exclude_ids,
        "googleSessionsDir": pathlib.Path(
            os.environ.get("CPTN_FLEET_SESSIONS_DIR")
            or data.get("googleSessionsDir")
            or "~/.pi/agent/sessions"
        ).expanduser(),
        "googleAuthPath": pathlib.Path(
            os.environ.get("CPTN_FLEET_AUTH_PATH")
            or data.get("googleAuthPath")
            or "~/.pi/agent/auth.json"
        ).expanduser(),
        "googleDailyUsd": google_daily,
        "googleStartUsd": google_start,
        "googleStopUsd": google_stop,
        "googleHostStartUsd": google_host_start,
        "googleHostStopUsd": google_host_stop,
        "googleRpd": int(
            float(os.environ.get("GOOGLE_RPD") or data.get("googleRpd") or DEFAULT_GOOGLE_RPD)
        ),
        "googleModels": tuple(data.get("googleModels") or DEFAULT_GOOGLE_MODELS),
    }


def parse_host_spec(spec: str) -> dict:
    if "=" not in spec:
        raise ValueError(
            f"invalid --host spec (expected name=local or name=ssh://target): {spec}"
        )
    name, rhs = spec.split("=", 1)
    name = name.strip()
    rhs = rhs.strip()
    if not name or not rhs:
        raise ValueError(f"invalid --host spec: {spec}")
    if rhs == "local":
        return {"name": name, "type": "local"}
    if rhs.startswith("ssh://"):
        target = rhs[len("ssh://") :].strip()
        if not target or target.startswith("-"):
            raise ValueError(f"invalid SSH target in --host spec: {spec}")
        return {"name": name, "type": "ssh", "target": target}
    raise ValueError(f"unsupported --host spec (expected local or ssh://target): {spec}")


def build_remote_script(
    exclude_thread_ids: list[str] | None = None,
    inbox_providers: list[str] | None = None,
    inbox_prefixes: list[str] | None = None,
    db_path: str | None = None,
    *,
    scan_google: bool = False,
    google_sessions_dir: str | None = None,
    now: datetime | None = None,
) -> str:
    now_dt = now or datetime.now(timezone.utc)
    cfg = {
        "dbPath": db_path,
        "excludeThreadIds": list(exclude_thread_ids or []),
        "inboxProviders": list(inbox_providers or []),
        "inboxPrefixes": list(inbox_prefixes or []),
        "scanGoogle": scan_google,
        "googleSessionsDir": google_sessions_dir,
        "dayStartIso": now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        "cacheCutoffIso": (now_dt - timedelta(hours=24)).isoformat().replace("+00:00", "Z"),
        "cooldownCutoffIso": (now_dt - timedelta(hours=COOLDOWN_LOOKBACK_HOURS))
        .isoformat()
        .replace("+00:00", "Z"),
    }
    return REMOTE_SCRIPT_TEMPLATE.replace("__CFG_JSON__", repr(cfg))


def scan_host(
    host: dict,
    cfg: dict,
    *,
    scan_google: bool = False,
    now: datetime | None = None,
) -> dict:
    htype = host.get("type", "local")
    host_sessions = host.get("googleSessionsDir")
    if not host_sessions and htype == "local":
        host_sessions = str(cfg.get("googleSessionsDir") or "~/.pi/agent/sessions")
    script = build_remote_script(
        exclude_thread_ids=cfg["excludeThreadIds"],
        inbox_providers=cfg["inboxProviders"],
        inbox_prefixes=cfg["inboxPrefixes"],
        db_path=host.get("dbPath"),
        scan_google=scan_google,
        google_sessions_dir=host_sessions,
        now=now,
    )
    try:
        if htype == "local":
            proc = subprocess.run(
                [sys.executable, "-c", script],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
        elif htype == "ssh":
            target = str(host.get("target") or "").strip()
            if not target or target.startswith("-"):
                return {"error": f"host {host.get('name')} invalid ssh target", "threads": []}
            proc = subprocess.run(
                [
                    "ssh",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "ConnectTimeout=5",
                    "--",
                    target,
                    "python3",
                    "-",
                ],
                input=script,
                capture_output=True,
                text=True,
                timeout=25,
                check=False,
            )
        else:
            return {"error": f"unsupported host type: {htype}", "threads": []}
        if proc.returncode != 0 or not proc.stdout.strip():
            return {"error": proc.stderr.strip() or f"exit {proc.returncode}", "threads": []}
        return json.loads(proc.stdout)
    except (subprocess.TimeoutExpired, OSError, ValueError) as exc:
        return {"error": str(exc), "threads": []}


def _minutes_until(iso_ts: str | None, now: datetime) -> int | None:
    if not iso_ts or not isinstance(iso_ts, str):
        return None
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, int((dt - now).total_seconds() // 60))
    except ValueError:
        return None


def _number(value: object) -> float:
    return (
        float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0
    )


def _num_int(value: object) -> int | None:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _bare_model(model: str | None) -> str:
    m = (model or "").strip()
    if "/" in m:
        m = m.split("/", 1)[1]
    return m.split(":", 1)[0].strip()


def _parse_duration_secs(text: str | None) -> float | None:
    if not text or not isinstance(text, str):
        return None
    parts = DURATION_PART_RE.findall(text.strip())
    if not parts:
        return None
    total = 0.0
    for amount, unit in parts:
        val = float(amount)
        u = unit.lower()
        if u == "ms":
            total += val / 1000.0
        elif u == "h":
            total += val * 3600.0
        elif u == "m":
            total += val * 60.0
        else:
            total += val
    return max(1.0, total) if total > 0 else None


def _extract_error_obj(raw: str) -> dict | None:
    text = raw.strip()
    for _ in range(3):
        idx = text.find("{")
        if idx < 0:
            return None
        try:
            obj = json.loads(text[idx:])
        except ValueError:
            return None
        if not isinstance(obj, dict):
            return None
        err = obj.get("error")
        if not isinstance(err, dict):
            return obj
        inner_msg = err.get("message")
        if isinstance(inner_msg, str) and inner_msg.strip().startswith("{"):
            text = inner_msg
            continue
        return err
    return None


def parse_google_429(
    error_message: str,
    msg_model: str | None,
    event_ts: datetime,
) -> dict | None:
    """Parse a Google/Pi 429 or RESOURCE_EXHAUSTED error into per-model cooldown metadata."""
    raw = str(error_message or "")
    upper = raw.upper()
    if (
        "429" not in raw
        and "RESOURCE_EXHAUSTED" not in upper
        and "RATE LIMIT" not in upper
        and "QUOTA EXCEEDED" not in upper
    ):
        return None

    err = _extract_error_obj(raw)
    quota_id: str | None = None
    quota_value: int | None = None
    violation_model: str | None = None
    retry_secs: float | None = None
    desc_parts: list[str] = []

    if isinstance(err, dict):
        msg_text = str(err.get("message") or "")
        desc_parts.append(msg_text)
        for detail in err.get("details") or []:
            if not isinstance(detail, dict):
                continue
            dtype = str(detail.get("@type") or "")
            if dtype.endswith("QuotaFailure"):
                for viol in detail.get("violations") or []:
                    if not isinstance(viol, dict):
                        continue
                    if not quota_id and viol.get("quotaId"):
                        quota_id = str(viol["quotaId"])
                    if quota_value is None and viol.get("quotaValue") is not None:
                        try:
                            quota_value = int(float(str(viol["quotaValue"])))
                        except ValueError:
                            pass
                    if viol.get("description"):
                        desc_parts.append(str(viol["description"]))
                    dims = viol.get("quotaDimensions") or {}
                    if isinstance(dims, dict) and dims.get("model") and not violation_model:
                        violation_model = _bare_model(str(dims["model"]))
            elif dtype.endswith("RetryInfo"):
                parsed = _parse_duration_secs(detail.get("retryDelay"))
                if parsed is not None:
                    retry_secs = parsed
    else:
        desc_parts.append(raw)

    combined = "\n".join(desc_parts)
    if not quota_id:
        m_qid = QUOTA_ID_TEXT_RE.search(combined)
        if m_qid:
            quota_id = m_qid.group(1)
    if quota_value is None:
        m_qval = QUOTA_VAL_TEXT_RE.search(combined)
        if m_qval:
            quota_value = int(m_qval.group(1))
    if not violation_model:
        m_mod = MODEL_TEXT_RE.search(combined)
        if m_mod:
            violation_model = _bare_model(m_mod.group(1))
    if retry_secs is None:
        m_retry = RETRY_IN_RE.search(combined)
        if m_retry:
            retry_secs = _parse_duration_secs(m_retry.group(1))

    # Fall back to the assistant message model only when the error doesn't specify one.
    model = violation_model or (_bare_model(msg_model) if msg_model else None) or None
    low = combined.lower()
    is_daily = bool(
        (quota_id and "perday" in quota_id.lower())
        or "per day" in low
        or "requests per day" in low
        or (retry_secs is not None and retry_secs >= 3600.0)
    )
    cooldown_secs = retry_secs if retry_secs is not None else float(DEFAULT_429_COOLDOWN_SECS)
    until_dt = event_ts + timedelta(seconds=cooldown_secs)
    return {
        "model": model,
        "quota_id": quota_id,
        "quota_value": quota_value,
        "is_daily": is_daily,
        "retry_after_secs": round(cooldown_secs, 1),
        "last_429_at": event_ts.isoformat().replace("+00:00", "Z"),
        "cooldown_until": until_dt.isoformat().replace("+00:00", "Z"),
        "ts": event_ts.timestamp(),
        "cooldown_until_ts": until_dt.timestamp(),
    }


def has_google_key(auth_path: pathlib.Path | None = None, env: dict | None = None) -> bool:
    env_map = os.environ if env is None else env
    if (env_map.get("GEMINI_API_KEY") or "").strip():
        return True
    path = auth_path if auth_path else pathlib.Path.home() / ".pi/agent/auth.json"
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    entry = data.get("google") if isinstance(data, dict) else None
    if isinstance(entry, str):
        return bool(entry.strip())
    if isinstance(entry, dict):
        return bool((entry.get("key") or entry.get("api_key") or "").strip())
    return False


def _is_completed_ok(msg: dict) -> bool:
    reason = str(msg.get("stopReason") or "")
    if reason in ("error", "aborted"):
        return False
    if reason in ("stop", "toolUse", "length"):
        return True
    usage = msg.get("usage") or {}
    return any(_number(usage.get(k)) > 0 for k in ("input", "output", "cacheRead", "cacheWrite"))


def _scan_google_summary(
    sessions_dir: pathlib.Path | None = None,
    *,
    now: datetime | None = None,
) -> dict:
    now_dt = now or datetime.now(timezone.utc)
    day_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    cache_cutoff = now_dt - timedelta(hours=24)
    cooldown_cutoff = now_dt - timedelta(hours=COOLDOWN_LOOKBACK_HOURS)
    mtime_floor = min(
        day_start.timestamp(), cache_cutoff.timestamp(), cooldown_cutoff.timestamp()
    )
    root = sessions_dir if sessions_dir else pathlib.Path.home() / ".pi/agent/sessions"

    reqs = 0
    spent = 0.0
    cache_read = 0.0
    prompt_tokens = 0.0
    latest_ok_by_model: dict[str, float] = {}
    latest_err_by_model: dict[str, tuple[float, str, str, str]] = {}

    if root.is_dir():
        for path in root.rglob("*.jsonl"):
            try:
                if path.stat().st_mtime < mtime_floor:
                    continue
                with path.open("r", encoding="utf-8", errors="replace") as handle:
                    for line in handle:
                        if '"google"' not in line:
                            continue
                        try:
                            obj = json.loads(line)
                        except ValueError:
                            continue
                        if obj.get("type") != "message":
                            continue
                        msg = obj.get("message") or {}
                        if msg.get("role") != "assistant" or msg.get("provider") != "google":
                            continue
                        ts_raw = obj.get("timestamp")
                        if not isinstance(ts_raw, str) or not ts_raw:
                            continue
                        try:
                            ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
                        except ValueError:
                            continue
                        if ts.tzinfo is None:
                            ts = ts.replace(tzinfo=timezone.utc)
                        ts_sec = ts.timestamp()
                        msg_model = _bare_model(msg.get("model"))
                        usage = msg.get("usage") or {}
                        if ts >= day_start:
                            reqs += 1
                            cost = (usage.get("cost") or {}).get("total")
                            if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                                spent += float(cost)
                        reason = str(msg.get("stopReason") or "")
                        if reason == "error":
                            if ts >= cooldown_cutoff:
                                err = str(msg.get("errorMessage") or "")
                                upper = err.upper()
                                if (
                                    "429" in err
                                    or "RESOURCE_EXHAUSTED" in upper
                                    or "RATE LIMIT" in upper
                                    or "QUOTA EXCEEDED" in upper
                                ):
                                    prev = latest_err_by_model.get(msg_model)
                                    if prev is None or ts_sec >= prev[0]:
                                        latest_err_by_model[msg_model] = (
                                            ts_sec,
                                            ts.isoformat().replace("+00:00", "Z"),
                                            msg_model,
                                            err[:2500],
                                        )
                        elif reason != "aborted":
                            if (
                                _is_completed_ok(msg)
                                and msg_model
                                and ts_sec > latest_ok_by_model.get(msg_model, 0.0)
                            ):
                                latest_ok_by_model[msg_model] = ts_sec
                            if ts >= cache_cutoff:
                                cache_read += _number(usage.get("cacheRead"))
                                prompt_tokens += sum(
                                    _number(usage.get(k))
                                    for k in ("input", "cacheRead", "cacheWrite")
                                )
            except OSError:
                continue

    return {
        "reqs": reqs,
        "spent": spent,
        "cacheRead": cache_read,
        "promptTokens": prompt_tokens,
        "latestOkByModel": latest_ok_by_model,
        "errors": [
            {"ts": t_iso, "model": mod, "errorMessage": emsg}
            for _, t_iso, mod, emsg in latest_err_by_model.values()
        ],
    }


def aggregate_google_quota(
    summaries: list[dict],
    auth_path: pathlib.Path | None = None,
    *,
    daily_usd: float = DEFAULT_GOOGLE_DAILY_USD,
    start_usd: float | None = None,
    stop_usd: float | None = None,
    spent_by_host: dict[str, float | None] | None = None,
    rpd: int = DEFAULT_GOOGLE_RPD,
    known_models: tuple[str, ...] = DEFAULT_GOOGLE_MODELS,
    env: dict | None = None,
    now: datetime | None = None,
) -> dict:
    """Merge per-host Google session summaries into budget, cache hit, and per-model 429s."""
    now_dt = now or datetime.now(timezone.utc)
    now_ts = now_dt.timestamp()
    key_ok = has_google_key(auth_path=auth_path, env=env)
    eff_start_usd = (
        float(start_usd)
        if start_usd is not None
        else (
            DEFAULT_GOOGLE_START_USD
            if daily_usd == DEFAULT_GOOGLE_DAILY_USD
            else round(daily_usd * 0.88, 2)
        )
    )
    eff_stop_usd = (
        float(stop_usd)
        if stop_usd is not None
        else (
            DEFAULT_GOOGLE_STOP_USD
            if daily_usd == DEFAULT_GOOGLE_DAILY_USD
            else round(daily_usd * 0.95, 2)
        )
    )
    spend_complete = (
        bool(spent_by_host) and all(v is not None for v in spent_by_host.values())
        if spent_by_host is not None
        else True
    )

    reqs = 0
    spent = 0.0
    cache_read = 0.0
    prompt_tokens = 0.0
    latest_429_by_model: dict[str, dict] = {}
    latest_ok_by_model: dict[str, float] = {}
    unscoped_429: dict | None = None

    for summary in summaries:
        if not isinstance(summary, dict):
            continue
        reqs += int(summary.get("reqs") or 0)
        spent += _number(summary.get("spent"))
        cache_read += _number(summary.get("cacheRead"))
        prompt_tokens += _number(summary.get("promptTokens"))
        for model, ts_val in (summary.get("latestOkByModel") or {}).items():
            m = _bare_model(str(model))
            t = _number(ts_val)
            if m and t > latest_ok_by_model.get(m, 0.0):
                latest_ok_by_model[m] = t
        for err_rec in summary.get("errors") or []:
            if not isinstance(err_rec, dict):
                continue
            ts_raw = err_rec.get("ts")
            if not isinstance(ts_raw, str) or not ts_raw:
                continue
            try:
                ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
            except ValueError:
                continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            cd = parse_google_429(
                str(err_rec.get("errorMessage") or ""),
                _bare_model(err_rec.get("model")),
                ts,
            )
            if cd is None:
                continue
            cmodel = cd["model"]
            if cmodel:
                prev = latest_429_by_model.get(cmodel)
                if prev is None or cd["ts"] >= prev["ts"]:
                    latest_429_by_model[cmodel] = cd
            elif unscoped_429 is None or cd["ts"] >= unscoped_429["ts"]:
                unscoped_429 = cd

    active_unscoped = (
        unscoped_429 if unscoped_429 and unscoped_429["cooldown_until_ts"] > now_ts else None
    )
    model_cooldowns: dict[str, dict] = {}
    for model, cd in sorted(latest_429_by_model.items()):
        # Clear a model's cooldown if it expired or a newer completed call succeeded.
        if cd["cooldown_until_ts"] <= now_ts:
            continue
        if latest_ok_by_model.get(model, 0.0) > cd["ts"]:
            continue
        model_cooldowns[model] = {
            "cooldown_until": cd["cooldown_until"],
            "minutes_to_reset": max(0, int((cd["cooldown_until_ts"] - now_ts) // 60)),
            "quota_id": cd["quota_id"],
            "quota_value": cd["quota_value"],
            "is_daily": cd["is_daily"],
            "last_429_at": cd["last_429_at"],
        }

    caps = []
    if daily_usd > 0:
        caps.append(max(0.0, (1.0 - spent / daily_usd) * 100.0))
    if rpd > 0:
        caps.append(max(0.0, (1.0 - reqs / rpd) * 100.0))
    budget_pct = max(0, min(100, int(min(caps)))) if caps else 100

    models_status: dict[str, dict] = {}
    all_models = sorted(set(known_models) | set(model_cooldowns.keys()))
    rpd_ok = rpd <= 0 or reqs < rpd
    spend_start_ok = spend_complete and spent < eff_start_usd and rpd_ok
    for model in all_models:
        cd = model_cooldowns.get(model)
        blocked = bool(active_unscoped) or (cd is not None)
        entry: dict = {
            "healthy": bool(key_ok) and not blocked and spend_start_ok,
            "blocked": blocked,
            "pct": None if not key_ok else (0 if blocked else budget_pct),
        }
        if cd is not None:
            entry.update(cd)
        elif active_unscoped is not None:
            entry.update(
                {
                    "cooldown_until": active_unscoped["cooldown_until"],
                    "minutes_to_reset": max(
                        0, int((active_unscoped["cooldown_until_ts"] - now_ts) // 60)
                    ),
                    "is_daily": active_unscoped["is_daily"],
                    "unscoped": True,
                }
            )
        models_status[model] = entry

    healthy_models = [m for m, info in models_status.items() if info.get("healthy")]
    pct: int | None
    if not key_ok:
        pct = None
    elif active_unscoped is not None:
        pct = 0
    else:
        pct = budget_pct

    return {
        "key_ok": key_ok,
        "pct": pct,
        "budget_pct": budget_pct if key_ok else None,
        "reqs": reqs,
        "spent_usd": round(spent, 2),
        "day_usd": round(daily_usd, 2),
        "start_usd": round(eff_start_usd, 2),
        "stop_usd": round(eff_stop_usd, 2),
        "spent_by_host": dict(spent_by_host) if spent_by_host is not None else None,
        "spend_complete": spend_complete,
        "cache_pct": round(100.0 * cache_read / prompt_tokens, 1) if prompt_tokens else None,
        "recent_429": bool(active_unscoped) or bool(model_cooldowns),
        "unscoped_429": bool(active_unscoped),
        "model_cooldowns": model_cooldowns,
        "models": models_status,
        "healthy_models": healthy_models,
    }


def scan_google_quota(
    sessions_dir: pathlib.Path | None = None,
    auth_path: pathlib.Path | None = None,
    *,
    daily_usd: float = DEFAULT_GOOGLE_DAILY_USD,
    rpd: int = DEFAULT_GOOGLE_RPD,
    known_models: tuple[str, ...] = DEFAULT_GOOGLE_MODELS,
    env: dict | None = None,
    now: datetime | None = None,
) -> dict:
    """Scan local Pi Google session logs for budget spend, cache hit rate, and 429s."""
    summary = _scan_google_summary(sessions_dir=sessions_dir, now=now)
    return aggregate_google_quota(
        [summary],
        auth_path=auth_path,
        daily_usd=daily_usd,
        rpd=rpd,
        known_models=known_models,
        env=env,
        now=now,
    )


def read_quota(
    cfg: dict,
    *,
    google_summaries: list[dict] | None = None,
    spent_by_host: dict[str, float | None] | None = None,
    now: datetime | None = None,
) -> dict:
    now_dt = now or datetime.now(timezone.utc)
    if google_summaries is not None:
        google = aggregate_google_quota(
            google_summaries,
            auth_path=cfg["googleAuthPath"],
            daily_usd=cfg["googleDailyUsd"],
            start_usd=cfg.get("googleStartUsd"),
            stop_usd=cfg.get("googleStopUsd"),
            spent_by_host=spent_by_host,
            rpd=cfg["googleRpd"],
            known_models=cfg["googleModels"],
            now=now_dt,
        )
    else:
        google = scan_google_quota(
            sessions_dir=cfg["googleSessionsDir"],
            auth_path=cfg["googleAuthPath"],
            daily_usd=cfg["googleDailyUsd"],
            rpd=cfg["googleRpd"],
            known_models=cfg["googleModels"],
            now=now_dt,
        )
    qa = shutil.which("quota-axi")
    cmd = [qa, "--json"] if qa else ["npx", "-y", "quota-axi", "--json"]
    try:
        proc = subprocess.run(
            cmd,
            cwd=tempfile.gettempdir(),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return {"error": str(exc), "google": google}
    idx = proc.stdout.find("{")
    if idx < 0:
        return {"error": proc.stderr.strip() or "no json", "google": google}
    try:
        data = json.loads(proc.stdout[idx:])
    except ValueError as exc:
        return {"error": f"invalid quota-axi json: {exc}", "google": google}
    out: dict = {}
    for p in data.get("providers", []):
        name = p.get("provider")
        if name in ("claude", "codex", "agy"):
            windows = {}
            resets = {}
            minutes = {}
            for w in p.get("windows", []):
                wid = w.get("id")
                if not wid:
                    continue
                windows[wid] = w.get("percentRemaining")
                if w.get("resetsAt"):
                    resets[wid] = w["resetsAt"]
                    minutes[wid] = _minutes_until(w["resetsAt"], now_dt)
            out[name] = {
                "stale": bool((p.get("state") or {}).get("stale")),
                "windows": windows,
                "resetsAt": resets,
                "minutesToReset": minutes,
            }
    out["google"] = google
    return out


def _google_model_routable(google_pool: dict, model: str) -> bool:
    if not google_pool.get("key_ok", False):
        return False
    if google_pool.get("unscoped_429"):
        return False
    bare = _bare_model(model)
    if bare in (google_pool.get("blocked_models") or {}):
        return False
    if bare in (google_pool.get("model_cooldowns") or {}):
        return False
    models = google_pool.get("models") or {}
    return not (bare in models and models[bare].get("blocked"))


def _google_model_healthy(google_pool: dict, model: str) -> bool:
    if not _google_model_routable(google_pool, model):
        return False
    if not google_pool.get("healthy", False):
        return False
    bare = _bare_model(model)
    models = google_pool.get("models") or {}
    if bare in models:
        return bool(models[bare].get("healthy"))
    return True


def _google_host_spent(info: dict, host_name: str) -> float:
    return float((info.get("spent_by_host") or {}).get(host_name) or 0.0)


def evaluate_pools(
    quota: dict,
    *,
    google_daily_usd: float | None = None,
    google_start_usd: float | None = None,
    google_stop_usd: float | None = None,
    google_host_start_usd: float | None = None,
    google_host_stop_usd: float | None = None,
    now: datetime | None = None,
) -> dict:
    now_dt = now or datetime.now(timezone.utc)
    pools: dict = {}

    # 1. Claude Pro
    cl = quota.get("claude") or {}
    cl_w = cl.get("windows") or {}
    cl_m = cl.get("minutesToReset") or {}
    cl_5h = _num_int(cl_w.get("five_hour"))
    cl_wk = _num_int(cl_w.get("seven_day"))
    cl_last_minutes = (
        cl_m.get("five_hour") is not None and cl_m["five_hour"] <= CLAUDE_5H_NO_FLOOR_MINUTES
    )
    cl_week_ok = cl_wk is not None and cl_wk > CLAUDE_WEEKLY_STOP
    cl_continue_ok = (
        cl_week_ok and cl_5h is not None and (cl_5h > CLAUDE_5H_STOP or cl_last_minutes)
    )
    cl_start_ok = (
        cl_week_ok
        and cl_5h is not None
        and (cl_5h >= CLAUDE_5H_START or (cl_last_minutes and cl_5h > 3))
    )
    cl_expiring = (
        cl_start_ok
        and cl_m.get("five_hour") is not None
        and cl_m["five_hour"] <= EXPIRING_5H_MINUTES
    )
    pools["claude"] = {
        "healthy": cl_start_ok,
        "continue_ok": cl_continue_ok,
        "five_hour": cl_5h,
        "weekly": cl_wk,
        "stop_limit": {
            "five_hour": 0 if cl_last_minutes else CLAUDE_5H_STOP,
            "weekly": CLAUDE_WEEKLY_STOP,
            "start_five_hour": 3 if cl_last_minutes else CLAUDE_5H_START,
        },
        "five_hour_min_to_reset": cl_m.get("five_hour"),
        "weekly_min_to_reset": cl_m.get("seven_day"),
        "expiring_5h": cl_expiring,
        "max_concurrent": 1,
        "stale": bool(cl.get("stale")),
    }

    # 2. Codex Plus
    cx = quota.get("codex") or {}
    cx_w = cx.get("windows") or {}
    cx_m = cx.get("minutesToReset") or {}
    cx_5h = _num_int(cx_w.get("five_hour"))
    cx_wk = _num_int(cx_w.get("weekly"))
    cx_min = cx_m.get("five_hour")
    cx_expiring = (
        (cx_5h is not None and cx_5h > CODEX_5H_EXPIRING_START)
        and (cx_wk is not None and cx_wk > CODEX_WEEKLY_STOP)
        and (cx_min is not None and cx_min <= EXPIRING_5H_MINUTES)
    )
    cx_start_ok = ((cx_5h is not None and cx_5h >= CODEX_5H_START) or cx_expiring) and (
        cx_wk is not None and cx_wk > CODEX_WEEKLY_STOP
    )
    cx_continue_ok = (cx_5h is not None and cx_5h > CODEX_5H_STOP) and (
        cx_wk is not None and cx_wk > CODEX_WEEKLY_STOP
    )
    pools["codex"] = {
        "healthy": cx_start_ok,
        "continue_ok": cx_continue_ok,
        "five_hour": cx_5h,
        "weekly": cx_wk,
        "stop_limit": {
            "five_hour": CODEX_5H_STOP,
            "weekly": CODEX_WEEKLY_STOP,
            "start_five_hour": CODEX_5H_START,
            "expiring_start_five_hour": CODEX_5H_EXPIRING_START,
        },
        "five_hour_min_to_reset": cx_min,
        "weekly_min_to_reset": cx_m.get("weekly"),
        "expiring_5h": cx_expiring,
        "max_concurrent": 1,
        "stale": bool(cx.get("stale")),
    }

    # 3. Antigravity Gemini
    agy = quota.get("agy") or {}
    agy_w = agy.get("windows") or {}
    agy_m = agy.get("minutesToReset") or {}
    ag_5h = _num_int(agy_w.get("gemini_5h"))
    ag_wk = _num_int(agy_w.get("gemini_weekly"))
    ag_healthy = (ag_5h is not None and ag_5h > 20) and (ag_wk is not None and ag_wk > 20)
    ag_expiring = (
        ag_healthy
        and (ag_5h is not None and ag_5h >= 25)
        and (ag_wk is not None and ag_wk >= 25)
        and agy_m.get("gemini_5h") is not None
        and agy_m["gemini_5h"] <= EXPIRING_5H_MINUTES
    )
    pools["agy_gemini"] = {
        "healthy": ag_healthy,
        "five_hour": ag_5h,
        "weekly": ag_wk,
        "stop_limit": {"five_hour": 20, "weekly": 20},
        "five_hour_min_to_reset": agy_m.get("gemini_5h"),
        "weekly_min_to_reset": agy_m.get("gemini_weekly"),
        "expiring_5h": ag_expiring,
        "max_concurrent": 2,
        "stale": bool(agy.get("stale")),
    }

    # 4. Antigravity Claude/GPT
    ac_5h = _num_int(agy_w.get("claude_gpt_5h"))
    ac_wk = _num_int(agy_w.get("claude_gpt_weekly"))
    ac_healthy = (ac_5h is not None and ac_5h > 30) and (ac_wk is not None and ac_wk > 30)
    ac_expiring = (
        ac_healthy
        and agy_m.get("claude_gpt_5h") is not None
        and agy_m["claude_gpt_5h"] <= EXPIRING_5H_MINUTES
    )
    pools["agy_claude"] = {
        "healthy": ac_healthy,
        "five_hour": ac_5h,
        "weekly": ac_wk,
        "stop_limit": {"five_hour": 30, "weekly": 30},
        "five_hour_min_to_reset": agy_m.get("claude_gpt_5h"),
        "weekly_min_to_reset": agy_m.get("claude_gpt_weekly"),
        "expiring_5h": ac_expiring,
        "max_concurrent": 1,
        "single_thread_only": True,
        "stale": bool(agy.get("stale")),
    }

    # 5. Pi Google API (with per-model 429 isolation and per-host spend caps)
    g = quota.get("google") or {}
    g_day_usd = float(
        google_daily_usd
        if google_daily_usd is not None
        else (g.get("day_usd") if g.get("day_usd") is not None else DEFAULT_GOOGLE_DAILY_USD)
    )
    g_start_usd = float(
        google_start_usd
        if google_start_usd is not None
        else (
            g.get("start_usd")
            if g.get("start_usd") is not None
            else (
                DEFAULT_GOOGLE_START_USD
                if g_day_usd == DEFAULT_GOOGLE_DAILY_USD
                else round(g_day_usd * 0.88, 2)
            )
        )
    )
    g_stop_usd = float(
        google_stop_usd
        if google_stop_usd is not None
        else (
            g.get("stop_usd")
            if g.get("stop_usd") is not None
            else (
                DEFAULT_GOOGLE_STOP_USD
                if g_day_usd == DEFAULT_GOOGLE_DAILY_USD
                else round(g_day_usd * 0.95, 2)
            )
        )
    )
    g_host_start_usd = float(
        google_host_start_usd
        if google_host_start_usd is not None
        else (
            g.get("host_start_usd")
            if g.get("host_start_usd") is not None
            else DEFAULT_GOOGLE_HOST_START_USD
        )
    )
    g_host_stop_usd = float(
        google_host_stop_usd
        if google_host_stop_usd is not None
        else (
            g.get("host_stop_usd")
            if g.get("host_stop_usd") is not None
            else DEFAULT_GOOGLE_HOST_STOP_USD
        )
    )
    g_key_ok = bool(g.get("key_ok"))
    g_unscoped = bool(g.get("unscoped_429"))
    g_models = g.get("models") or {}
    g_cooldowns = g.get("model_cooldowns") or {}
    g_blocked_models = g.get("blocked_models") or {}
    g_pct = _num_int(g.get("pct"))
    g_budget_pct = _num_int(g.get("budget_pct"))
    if g_budget_pct is None:
        g_budget_pct = g_pct
    # Legacy callers may pass only recent_429=True without per-model cooldowns.
    legacy_global_429 = (
        bool(g.get("recent_429")) and not g_cooldowns and not g_models and not g_blocked_models
    )
    if legacy_global_429:
        g_unscoped = True
    g_spent = _number(g.get("spent_usd"))
    g_spend_complete = bool(g.get("spend_complete", True))
    g_rpd_ok = g_budget_pct is None or g_budget_pct > 0
    if g_models:
        any_model_healthy = any(not bool(info.get("blocked")) for info in g_models.values())
    else:
        any_model_healthy = "gemini-helium" not in g_blocked_models
    g_healthy = (
        g_key_ok
        and g_spend_complete
        and not g_unscoped
        and g_spent < g_start_usd
        and g_rpd_ok
        and any_model_healthy
    )
    g_continue = g_key_ok and not g_unscoped and g_spent < g_stop_usd and g_rpd_ok
    healthy_models = (
        [m for m, info in sorted(g_models.items()) if info.get("healthy")]
        if g_models
        else list(g.get("healthy_models") or [])
    )
    stop_pct = max(0, int(100 - 100 * g_stop_usd / g_day_usd)) if g_day_usd > 0 else 0
    g_min = 24 * 60 - (now_dt.hour * 60 + now_dt.minute)
    pools["google"] = {
        "healthy": g_healthy,
        "continue_ok": g_continue,
        "key_ok": g_key_ok,
        "pct": 0 if (g_key_ok and g_unscoped) else g_budget_pct,
        "budget_pct": g_budget_pct,
        "reqs": g.get("reqs", 0),
        "spent_usd": round(g_spent, 2),
        "day_usd": round(g_day_usd, 2),
        "start_usd": round(g_start_usd, 2),
        "stop_usd": round(g_stop_usd, 2),
        "host_start_usd": round(g_host_start_usd, 2),
        "host_stop_usd": round(g_host_stop_usd, 2),
        "spent_by_host": g.get("spent_by_host"),
        "spend_complete": g_spend_complete,
        "cache_pct": g.get("cache_pct"),
        "recent_429": bool(g.get("recent_429"))
        or bool(g_cooldowns)
        or bool(g_blocked_models)
        or g_unscoped,
        "unscoped_429": g_unscoped,
        "model_cooldowns": g_cooldowns,
        "blocked_models": g_blocked_models,
        "models": g_models,
        "healthy_models": healthy_models,
        "stop_limit": {"pct": stop_pct},
        "min_to_reset": g_min,
        "expiring_5h": False,
        "max_concurrent": 3,
    }

    return pools


def _candidate(
    pool: str,
    host: dict,
    task_class: str,
    pools: dict,
    *,
    google_host_start_usd: float | None = None,
) -> dict | None:
    info = pools.get(pool) or {}
    if not info.get("healthy"):
        return None
    if pool == "google":
        h_start = (
            float(google_host_start_usd)
            if google_host_start_usd is not None
            else float(
                info.get("host_start_usd")
                if info.get("host_start_usd") is not None
                else DEFAULT_GOOGLE_HOST_START_USD
            )
        )
        if _google_host_spent(info, str(host.get("name") or "")) >= h_start:
            return None
    htype = host.get("type", "local")
    native_agy = bool(host.get("nativeAntigravity", htype == "local"))
    claude_easy_via_pi = bool(host.get("claudeEasyViaPi", htype == "local"))

    spec: dict = {
        "pool": pool,
        "expiring_5h": bool(info.get("expiring_5h")),
        "max_concurrent": info.get("max_concurrent", 1),
    }
    if pool == "google":
        spec["headroom_pct"] = info.get("budget_pct", info.get("pct"))
    else:
        vals = [v for v in (info.get("five_hour"), info.get("weekly")) if isinstance(v, int)]
        spec["headroom_pct"] = min(vals) if vals else None

    if task_class == "review":
        if pool == "codex":
            spec.update(
                {
                    "instanceId": "codex",
                    "model": "gpt-6.2-sol",
                    "options": {"reasoningEffort": "high"},
                }
            )
        elif pool == "google":
            if not _google_model_healthy(info, "gemini-4-neon"):
                return None
            spec.update(
                {
                    "instanceId": "pi",
                    "model": "google/gemini-4-neon",
                    "options": {"thinking": "high"},
                }
            )
        elif pool == "agy_gemini":
            spec.update(
                {
                    "instanceId": "pi",
                    "model": "antigravity/gemini-4-neon",
                    "options": {"thinking": "high"},
                }
            )
        else:
            return None
    elif task_class == "hard_code":
        if pool == "agy_gemini":
            spec.update(
                {
                    "instanceId": "pi",
                    "model": "antigravity/gemini-4-neon",
                    "options": {"thinking": "high"},
                }
            )
        elif pool == "google":
            if not _google_model_healthy(info, "gemini-4-neon"):
                return None
            spec.update(
                {
                    "instanceId": "pi",
                    "model": "google/gemini-4-neon",
                    "options": {"thinking": "high"},
                }
            )
        elif pool == "agy_claude":
            if native_agy:
                spec.update(
                    {
                        "instanceId": "antigravity",
                        "model": "claude-opus-5-5",
                        "options": {"thought_level": "medium"},
                        "single_thread_only": True,
                    }
                )
            else:
                spec.update(
                    {
                        "instanceId": "pi",
                        "model": "antigravity/claude-opus-5-5",
                        "options": {"thinking": "medium"},
                        "single_thread_only": True,
                    }
                )
        elif pool == "claude":
            spec.update(
                {
                    "instanceId": "claudeAgent",
                    "model": "claude-opus-5-6",
                    "options": {"effort": "medium"},
                }
            )
        elif pool == "codex":
            spec.update(
                {
                    "instanceId": "codex",
                    "model": "gpt-6.2-sol",
                    "options": {"reasoningEffort": "medium"},
                    "only_if_no_reviews_waiting": True,
                }
            )
        else:
            return None
    elif task_class == "easy_code":
        if pool == "agy_gemini":
            spec.update(
                {
                    "instanceId": "pi",
                    "model": "antigravity/gemini-helium",
                    "options": {"thinking": "high"},
                }
            )
        elif pool == "google":
            if not _google_model_healthy(info, "gemini-helium"):
                return None
            spec.update(
                {
                    "instanceId": "pi",
                    "model": "google/gemini-helium",
                    "options": {"thinking": "high"},
                }
            )
        elif pool == "claude":
            if claude_easy_via_pi:
                spec.update(
                    {
                        "instanceId": "pi",
                        "model": "claude-bridge/claude-sonnet-5-6",
                        "options": {"thinking": "low"},
                    }
                )
            else:
                spec.update(
                    {
                        "instanceId": "claudeAgent",
                        "model": "claude-sonnet-5-6",
                        "options": {"effort": "low"},
                    }
                )
        elif pool == "codex":
            spec.update(
                {
                    "instanceId": "codex",
                    "model": "gpt-6.2-sol",
                    "options": {"reasoningEffort": "low"},
                    "only_if_no_reviews_waiting": True,
                }
            )
        else:
            return None
    elif task_class == "audit":
        if pool == "google":
            if not (
                _google_model_healthy(info, "gemini-4-neon")
                and _google_model_healthy(info, "gemini-helium")
            ):
                return None
            spec.update(
                {
                    "instanceId": "pi",
                    "model": "google/gemini-4-neon",
                    "options": {"thinking": "medium"},
                    "subagent_model": {
                        "instanceId": "pi",
                        "model": "google/gemini-helium",
                        "options": {"thinking": "high"},
                    },
                }
            )
        elif pool == "agy_gemini":
            spec.update(
                {
                    "instanceId": "pi",
                    "model": "antigravity/gemini-4-neon",
                    "options": {"thinking": "medium"},
                    "subagent_model": {
                        "instanceId": "pi",
                        "model": "antigravity/gemini-helium",
                        "options": {"thinking": "high"},
                    },
                }
            )
        else:
            return None
    else:
        return None
    return spec


def build_routing(
    pools: dict,
    hosts: list[dict] | None = None,
    *,
    google_host_start_usd: float | None = None,
) -> dict:
    host_list = hosts if hosts else [{"name": "local", "type": "local"}]
    base_order = {
        "review": ["codex", "google", "agy_gemini"],
        "hard_code": ["agy_gemini", "google", "agy_claude", "claude", "codex"],
        "easy_code": ["agy_gemini", "google", "claude", "codex"],
        "audit": ["google", "agy_gemini"],
    }
    routing: dict = {}
    for host in host_list:
        hname = host["name"]
        host_map: dict = {}
        for task_class, order in base_order.items():
            cands = []
            for idx, pool in enumerate(order):
                cand = _candidate(
                    pool,
                    host,
                    task_class,
                    pools,
                    google_host_start_usd=google_host_start_usd,
                )
                if cand is None:
                    continue
                expiring_rank = (
                    0
                    if (cand["expiring_5h"] and not cand.get("only_if_no_reviews_waiting"))
                    else 1
                )
                info = pools.get(pool) or {}
                tight_weekly = (
                    (pool == "agy_gemini" and (info.get("weekly") or 0) <= 25)
                    or (
                        pool == "claude"
                        and (
                            (info.get("five_hour") or 0) <= CLAUDE_5H_START
                            or (info.get("weekly") or 0) <= 45
                        )
                    )
                    or (
                        pool == "agy_claude"
                        and (
                            (info.get("five_hour") or 0) <= 35 or (info.get("weekly") or 0) <= 35
                        )
                    )
                )
                tight_rank = 1 if tight_weekly else 0
                cands.append((expiring_rank, tight_rank, idx, cand))
            cands.sort(key=lambda item: (item[0], item[1], item[2]))
            host_map[task_class] = [c for _, _, _, c in cands]
        routing[hname] = host_map
    return routing


def _thread_pool(provider: str, model: str) -> str | None:
    p = (provider or "").lower()
    m = (model or "").lower()
    if p == "codex" or m.startswith("openai-codex/"):
        return "codex"
    if p == "claudeagent" or m.startswith("claude-bridge/"):
        return "claude"
    if m.startswith("google/"):
        return "google"
    if p == "antigravity" or m.startswith("antigravity/"):
        if "claude" in m or "gpt" in m:
            return "agy_claude"
        return "agy_gemini"
    return None


def find_stop_limit_breaches(
    hosts_data: dict[str, dict],
    pools: dict,
    *,
    google_host_stop_usd: float | None = None,
) -> list[dict]:
    breaches = []
    for hname, data in hosts_data.items():
        for thread in data.get("threads") or []:
            if thread.get("status") not in ("running", "starting", "preparing", "queued"):
                continue
            model = thread.get("model", "")
            pool = _thread_pool(thread.get("provider", ""), model)
            if not pool:
                continue
            info = pools.get(pool) or {}
            ok = bool(info.get("continue_ok", info.get("healthy")))
            if pool == "google" and ok:
                h_stop = (
                    float(google_host_stop_usd)
                    if google_host_stop_usd is not None
                    else float(
                        info.get("host_stop_usd")
                        if info.get("host_stop_usd") is not None
                        else DEFAULT_GOOGLE_HOST_STOP_USD
                    )
                )
                if _google_host_spent(info, hname) >= h_stop or not _google_model_routable(
                    info, model
                ):
                    ok = False
            if not ok:
                breaches.append(
                    {
                        "host": hname,
                        "threadId": thread["threadId"],
                        "title": thread["title"],
                        "pool": pool,
                        "model": model,
                        "poolState": info,
                    }
                )
    return breaches


def diff_mirage_inbox(
    host_data: dict,
    *,
    state_path: pathlib.Path,
    env_id: str = "",
    peek: bool = False,
) -> dict:
    raw = host_data.pop("mirageInboxRaw", None)
    if raw is None:
        return {
            "error": host_data.get("error") or "inbox unavailable",
            "newGchatMessages": [],
            "newConsults": [],
            "consultUpdates": [],
            "newCases": [],
            "caseUpdates": [],
        }
    current = {item["threadId"]: item for item in raw}
    if not state_path.is_file():
        if not peek:
            _atomic_write_text(state_path, json.dumps(current, indent=2) + "\n")
        return {
            "baselineInitialized": True,
            "trackedCount": len(current),
            "newGchatMessages": [],
            "newConsults": [],
            "consultUpdates": [],
            "newCases": [],
            "caseUpdates": [],
        }
    try:
        prev = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        prev = {}
    new_gchat = []
    new_consults = []
    consult_updates = []
    new_cases = []
    case_updates = []
    for tid, cur in current.items():
        old = prev.get(tid)
        link = f"[{cur['title']}](t3-thread://v2/{env_id}/{tid})" if env_id else cur["title"]
        if old is None:
            entry = {
                "threadId": tid,
                "title": cur["title"],
                "link": link,
                "itemCount": cur["itemCount"],
                "preview": cur["lastPreview"],
            }
            if cur["kind"] == "consult":
                new_consults.append(entry)
            elif cur["kind"] == "gchat":
                new_gchat.append({**entry, "newThread": True})
            else:
                new_cases.append(entry)
        else:
            delta = cur["itemCount"] - int(old.get("itemCount", 0))
            if delta > 0 or cur["maxOrdinal"] > int(old.get("maxOrdinal", -1)):
                entry = {
                    "threadId": tid,
                    "title": cur["title"],
                    "link": link,
                    "newItems": max(delta, 1),
                    "preview": cur["lastPreview"],
                }
                if cur["kind"] == "gchat":
                    new_gchat.append(entry)
                elif cur["kind"] == "consult":
                    consult_updates.append(entry)
                else:
                    case_updates.append(entry)
    if not peek:
        _atomic_write_text(state_path, json.dumps(current, indent=2) + "\n")
    return {
        "trackedCount": len(current),
        "newGchatMessages": new_gchat,
        "newConsults": new_consults,
        "consultUpdates": consult_updates,
        "newCases": new_cases,
        "caseUpdates": case_updates,
    }


def _find_render_script() -> pathlib.Path | None:
    here = pathlib.Path(__file__).resolve().parent
    for name in ("render-status-html.py", "executable_render-status-html.py"):
        candidate = here / name
        if candidate.is_file():
            return candidate
    found = shutil.which("render-status-html.py")
    return pathlib.Path(found) if found else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default=None, help="Path to cptn-fleet config JSON")
    ap.add_argument("--no-quota", action="store_true", help="Skip quota polling and routing")
    ap.add_argument("--peek-inbox", action="store_true", help="Diff inbox without writing state")
    ap.add_argument(
        "--no-render", action="store_true", help="Do not invoke render-status-html.py"
    )
    ap.add_argument("--local-only", action="store_true", help="Scan only local hosts")
    ap.add_argument(
        "--host",
        action="append",
        default=[],
        help="Override hosts (repeatable: name=local or name=ssh://user@host)",
    )
    ap.add_argument("--inbox-host", default=None, help="Host name to diff inbox threads from")
    ap.add_argument("--inbox-state", default=None, help="Override inbox state JSON path")
    ap.add_argument("--sessions-dir", default=None, help="Override Pi sessions directory")
    ap.add_argument("--auth-path", default=None, help="Override Pi auth.json path")
    ap.add_argument(
        "--google-host-start-usd",
        type=float,
        default=None,
        help="Do not start new paid Google workers on a host at or above this spend",
    )
    ap.add_argument(
        "--google-host-stop-usd",
        type=float,
        default=None,
        help="Report running paid Google workers as breaches at or above this host spend",
    )
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    if args.host:
        cfg["hosts"] = [parse_host_spec(spec) for spec in args.host]
    if args.local_only:
        cfg["hosts"] = [h for h in cfg["hosts"] if h.get("type", "local") == "local"]
    if args.inbox_host is not None:
        cfg["inboxHost"] = args.inbox_host
    if args.inbox_state:
        cfg["inboxStatePath"] = pathlib.Path(args.inbox_state).expanduser()
    if args.sessions_dir:
        cfg["googleSessionsDir"] = pathlib.Path(args.sessions_dir).expanduser()
    if args.auth_path:
        cfg["googleAuthPath"] = pathlib.Path(args.auth_path).expanduser()
    if args.google_host_start_usd is not None:
        cfg["googleHostStartUsd"] = args.google_host_start_usd
    if args.google_host_stop_usd is not None:
        cfg["googleHostStopUsd"] = args.google_host_stop_usd

    now_dt = datetime.now(timezone.utc)
    hosts_data: dict[str, dict] = {}
    google_summaries: list[dict] = []
    spent_by_host: dict[str, float | None] = {}
    for host in cfg["hosts"]:
        hdata = scan_host(host, cfg, scan_google=not args.no_quota, now=now_dt)
        gsummary = hdata.pop("googleSummary", None)
        if isinstance(gsummary, dict):
            google_summaries.append(gsummary)
            spent_by_host[host["name"]] = round(_number(gsummary.get("spent")), 2)
        else:
            spent_by_host[host["name"]] = None
        hosts_data[host["name"]] = hdata

    inbox_host_name = cfg["inboxHost"]
    if not inbox_host_name and cfg["hosts"]:
        ssh_hosts = [h["name"] for h in cfg["hosts"] if h.get("type") == "ssh"]
        inbox_host_name = ssh_hosts[0] if ssh_hosts else cfg["hosts"][0]["name"]

    inbox_env_id = cfg["inboxEnvId"]
    for host in cfg["hosts"]:
        if host["name"] == inbox_host_name and host.get("envId"):
            inbox_env_id = host["envId"]
            break

    mirage_inbox: dict
    if inbox_host_name and inbox_host_name in hosts_data:
        mirage_inbox = diff_mirage_inbox(
            hosts_data[inbox_host_name],
            state_path=cfg["inboxStatePath"],
            env_id=inbox_env_id,
            peek=args.peek_inbox,
        )
    else:
        mirage_inbox = {
            "error": "inbox host unavailable",
            "newGchatMessages": [],
            "newConsults": [],
            "consultUpdates": [],
            "newCases": [],
            "caseUpdates": [],
        }
    for data in hosts_data.values():
        data.pop("mirageInboxRaw", None)

    quota = (
        {}
        if args.no_quota
        else read_quota(
            cfg,
            google_summaries=google_summaries,
            spent_by_host=spent_by_host,
            now=now_dt,
        )
    )
    pools = (
        {}
        if args.no_quota
        else evaluate_pools(
            quota,
            google_daily_usd=cfg["googleDailyUsd"],
            google_start_usd=cfg["googleStartUsd"],
            google_stop_usd=cfg["googleStopUsd"],
            google_host_start_usd=cfg["googleHostStartUsd"],
            google_host_stop_usd=cfg["googleHostStopUsd"],
            now=now_dt,
        )
    )
    routing = (
        {}
        if args.no_quota
        else build_routing(
            pools,
            hosts=cfg["hosts"],
            google_host_start_usd=cfg["googleHostStartUsd"],
        )
    )
    breaches = (
        []
        if args.no_quota
        else find_stop_limit_breaches(
            hosts_data,
            pools,
            google_host_stop_usd=cfg["googleHostStopUsd"],
        )
    )

    payload: dict = {
        "hosts": hosts_data,
        "mirageInbox": mirage_inbox,
        "quota": quota,
        "pools": pools,
        "routing": routing,
        "stopLimitBreaches": breaches,
    }
    raw_json = json.dumps(payload, indent=2)

    if not args.no_quota and not args.no_render:
        render_script = _find_render_script()
        if render_script is not None:
            cmd = [sys.executable, str(render_script), "--monitor-json", "-"]
            if args.config:
                cmd.extend(["--config", args.config])
            try:
                subprocess.run(
                    cmd,
                    input=raw_json,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
            except (subprocess.TimeoutExpired, OSError) as exc:
                print(f"warning: render failed: {exc}", file=sys.stderr)

    print(raw_json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
