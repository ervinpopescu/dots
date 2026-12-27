"""Self-contained host scanner run locally by import or remotely over SSH."""

from __future__ import annotations

import json
import math
import pathlib
import re
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

DEFAULT_429_COOLDOWN_SECS = 600
DURATION_PART_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)(?![A-Za-z])", re.IGNORECASE)
RETRY_IN_RE = re.compile(
    r"retry\s+in\s+((?:\d+(?:\.\d+)?(?:ms|h|m|s)\s*)+)(?![A-Za-z0-9])", re.IGNORECASE
)
MODEL_TEXT_RE = re.compile(r"\bmodel:\s*([A-Za-z0-9._/-]+)", re.IGNORECASE)
QUOTA_ID_TEXT_RE = re.compile(r"\bquotaId[\"']?\s*[:=]\s*[\"']?([A-Za-z0-9._-]+)")
QUOTA_VAL_TEXT_RE = re.compile(r"\blimit:\s*(\d+)\b", re.IGNORECASE)
QUOTA_RE = re.compile(
    r"(usage limit|5-hour|third-party usage|429|resource_exhausted|rate[ -]?limit|"
    r"quota.*(reached|exceeded|exhausted)|acp turn exceeded|timed out|deadline)",
    re.IGNORECASE,
)


def parse_iso_utc(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith("Z") else raw)
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def opt_num(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        num = float(value)
        return num if math.isfinite(num) else None
    return None


def number(value: object) -> float:
    return opt_num(value) or 0.0


def num_int(value: object) -> int | None:
    num = opt_num(value)
    return int(num) if num is not None else None


def json_dict(raw: object) -> dict:
    if not raw:
        return {}
    try:
        obj = json.loads(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return {}
    return obj if isinstance(obj, dict) else {}


def bare_model(model: str | None) -> str:
    m = (model or "").strip()
    return (m.split("/", 1)[1] if "/" in m else m).split(":", 1)[0].strip()


def parse_duration_secs(text: str | None) -> float | None:
    parts = DURATION_PART_RE.findall(text.strip()) if isinstance(text, str) and text else []
    if not parts:
        return None
    mult = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
    total = sum(float(n) * mult[u.lower()] for n, u in parts)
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
        err = obj.get("error") if isinstance(obj, dict) else None
        if not isinstance(err, dict):
            return obj if isinstance(obj, dict) else None
        inner = err.get("message")
        if isinstance(inner, str) and inner.strip().startswith("{"):
            text = inner
            continue
        return err
    return None


def parse_google_429(
    error_message: str,
    msg_model: str | None,
    event_ts: datetime,
    cooldown_default_secs: int = DEFAULT_429_COOLDOWN_SECS,
) -> dict | None:
    raw = str(error_message or "")
    upper = raw.upper()
    if not any(
        tok in upper for tok in ("429", "RESOURCE_EXHAUSTED", "RATE LIMIT", "QUOTA EXCEEDED")
    ):
        return None
    err = _extract_error_obj(raw)
    quota_id: str | None = None
    quota_value: int | None = None
    violation_model: str | None = None
    retry_secs: float | None = None
    parts: list[str] = [str(err.get("message") or "")] if err is not None else [raw]
    for detail in (err.get("details") or []) if err is not None else ():
        if not isinstance(detail, dict):
            continue
        dtype = str(detail.get("@type") or "")
        if dtype.endswith("QuotaFailure"):
            for viol in detail.get("violations") or ():
                if not isinstance(viol, dict):
                    continue
                quota_id = quota_id or (str(viol["quotaId"]) if viol.get("quotaId") else None)
                if quota_value is None and viol.get("quotaValue") is not None:
                    try:
                        quota_value = int(float(str(viol["quotaValue"])))
                    except ValueError:
                        pass
                if viol.get("description"):
                    parts.append(str(viol["description"]))
                dims = viol.get("quotaDimensions") or {}
                if isinstance(dims, dict) and dims.get("model") and not violation_model:
                    violation_model = bare_model(str(dims["model"]))
        elif dtype.endswith("RetryInfo"):
            parsed = parse_duration_secs(detail.get("retryDelay"))
            retry_secs = retry_secs if parsed is None else parsed

    combined = "\n".join(parts)
    if not quota_id and (m := QUOTA_ID_TEXT_RE.search(combined)):
        quota_id = m.group(1)
    if quota_value is None and (m := QUOTA_VAL_TEXT_RE.search(combined)):
        quota_value = int(m.group(1))
    if not violation_model and (m := MODEL_TEXT_RE.search(combined)):
        violation_model = bare_model(m.group(1))
    if retry_secs is None and (m := RETRY_IN_RE.search(combined)):
        retry_secs = parse_duration_secs(m.group(1))

    low = combined.lower()
    is_daily = bool(
        (quota_id and "perday" in quota_id.lower())
        or "per day" in low
        or "requests per day" in low
        or (retry_secs is not None and retry_secs >= 3600.0)
    )
    secs = retry_secs if retry_secs is not None else float(cooldown_default_secs)
    until_dt = event_ts + timedelta(seconds=secs)
    return {
        "model": violation_model or (bare_model(msg_model) if msg_model else None) or None,
        "quota_id": quota_id,
        "quota_value": quota_value,
        "is_daily": is_daily,
        "retry_after_secs": round(secs, 1),
        "last_429_at": event_ts.isoformat().replace("+00:00", "Z"),
        "cooldown_until": until_dt.isoformat().replace("+00:00", "Z"),
        "ts": event_ts.timestamp(),
        "cooldown_until_ts": until_dt.timestamp(),
    }


def _keep_err(bucket: list[tuple[float, float, dict]], ts_sec: float, cd_end: float, rec: dict):
    if any(t >= ts_sec and e >= cd_end for t, e, _ in bucket):
        return bucket
    return [x for x in bucket if not (x[0] <= ts_sec and x[1] <= cd_end)] + [
        (ts_sec, cd_end, rec)
    ]


def _scan_google(
    sessions_dir: str | None, day_iso: str, cache_iso: str, cd_iso: str, cd_secs: int
) -> dict:
    root = (
        pathlib.Path(sessions_dir).expanduser()
        if sessions_dir
        else pathlib.Path.home() / ".pi/agent/sessions"
    )
    if not root.is_dir():
        return {
            "error": f"sessions directory not found: {root}",
            "reqs": 0,
            "spent": None,
            "cacheRead": 0.0,
            "promptTokens": 0.0,
            "latestOkByModel": {},
            "errors": [],
        }
    day_start, cache_cut, cd_cut = (
        parse_iso_utc(day_iso),
        parse_iso_utc(cache_iso),
        parse_iso_utc(cd_iso),
    )
    assert day_start and cache_cut and cd_cut
    mtime_floor = min(day_start.timestamp(), cache_cut.timestamp(), cd_cut.timestamp())
    reqs, spent, cache_read, prompt_tokens = 0, 0.0, 0.0, 0.0
    latest_ok: dict[str, float] = {}
    frontier: dict[str, list[tuple[float, float, dict]]] = {}
    for path in root.rglob("*.jsonl"):
        try:
            if path.stat().st_mtime < mtime_floor:
                continue
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if '"google"' not in line:
                        continue
                    obj = json_dict(line)
                    msg = obj.get("message") if obj.get("type") == "message" else None
                    if (
                        not isinstance(msg, dict)
                        or msg.get("role") != "assistant"
                        or msg.get("provider") != "google"
                    ):
                        continue
                    ts = parse_iso_utc(obj.get("timestamp"))
                    if ts is None:
                        continue
                    m = bare_model(msg.get("model"))
                    usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
                    if ts >= day_start:
                        reqs += 1
                        cost_obj = usage.get("cost")
                        cost = opt_num(
                            cost_obj.get("total") if isinstance(cost_obj, dict) else None
                        )
                        spent += cost if cost is not None else 0.0
                    reason = str(msg.get("stopReason") or "")
                    if reason == "error":
                        if ts >= cd_cut and (
                            cd := parse_google_429(
                                str(msg.get("errorMessage") or ""), m, ts, cd_secs
                            )
                        ):
                            key = cd["model"] or ""
                            frontier[key] = _keep_err(
                                frontier.get(key, []), cd["ts"], cd["cooldown_until_ts"], cd
                            )
                    elif reason != "aborted":
                        ok = reason in ("stop", "toolUse", "length") or any(
                            number(usage.get(k)) > 0
                            for k in ("input", "output", "cacheRead", "cacheWrite")
                        )
                        if ok and m and ts.timestamp() > latest_ok.get(m, 0.0):
                            latest_ok[m] = ts.timestamp()
                        if ts >= cache_cut:
                            cache_read += number(usage.get("cacheRead"))
                            prompt_tokens += sum(
                                number(usage.get(k)) for k in ("input", "cacheRead", "cacheWrite")
                            )
        except OSError:
            continue
    return {
        "reqs": reqs,
        "spent": spent,
        "cacheRead": cache_read,
        "promptTokens": prompt_tokens,
        "latestOkByModel": latest_ok,
        "errors": [rec for bucket in frontier.values() for _, _, rec in bucket],
    }


def _run_queries(con: sqlite3.Connection, cfg: dict) -> tuple[list[dict], list[dict], str | None]:
    out: list[dict] = []
    inbox: list[dict] = []
    inbox_err: str | None = None
    exclude = set(cfg.get("excludeThreadIds") or ())
    active = ("running", "starting", "preparing", "queued", "failed", "interrupted")
    rows = con.execute(
        """WITH latest_runs AS (SELECT r.*, ROW_NUMBER() OVER (PARTITION BY r.thread_id ORDER BY r.ordinal DESC) AS rn FROM orchestration_v2_projection_runs r)
        SELECT t.thread_id, t.title, t.updated_at, r.run_id, r.ordinal, r.provider, r.provider_instance_id, r.status AS run_status, r.completed_at, r.payload_json AS run_payload
        FROM orchestration_v2_projection_threads t JOIN latest_runs r ON r.thread_id = t.thread_id AND r.rn = 1
        WHERE t.archived_at IS NULL AND t.deleted_at IS NULL AND (
            r.status IN ('running', 'starting', 'preparing', 'queued', 'failed', 'interrupted')
            OR t.thread_id IN (SELECT t2.thread_id FROM orchestration_v2_projection_threads t2 WHERE t2.archived_at IS NULL AND t2.deleted_at IS NULL ORDER BY t2.updated_at DESC LIMIT 60)
        ) ORDER BY t.updated_at DESC"""
    ).fetchall()
    for row in rows:
        try:
            if row["thread_id"] in exclude:
                continue
            rp = json_dict(row["run_payload"])
            sel = rp.get("modelSelection")
            model = (
                (sel.get("model") if isinstance(sel, dict) else None)
                or rp.get("model")
                or rp.get("executedModel")
                or ""
            )
            items = con.execute(
                "SELECT type, status, payload_json FROM orchestration_v2_projection_turn_items WHERE thread_id = ? AND run_id = ? ORDER BY ordinal DESC LIMIT 8",
                (row["thread_id"], row["run_id"]),
            ).fetchall()
            hits = []
            for it in items:
                p = json_dict(it["payload_json"])
                if it["type"] == "error":
                    hits.append(
                        f"error:{str(p.get('text') or p.get('message') or p.get('title') or p)[:220]}"
                    )
                    break
                txt = str(p.get("text") or p.get("message") or "")
                if (
                    it["type"] in ("assistant_message", "system_notice")
                    and QUOTA_RE.search(txt)
                    and len(txt) < 400
                ):
                    hits.append(f"quota_msg:{txt.strip()[:220]}")
                    break
            if row["run_status"] in active or hits:
                out.append(
                    {
                        "threadId": row["thread_id"],
                        "title": row["title"],
                        "provider": row["provider_instance_id"] or row["provider"],
                        "model": model,
                        "runOrdinal": row["ordinal"],
                        "status": row["run_status"],
                        "updatedAt": row["updated_at"],
                        "alerts": hits,
                    }
                )
        except (sqlite3.Error, ValueError, TypeError, KeyError):
            continue

    providers, prefixes = list(cfg.get("inboxProviders") or ()), list(
        cfg.get("inboxPrefixes") or ()
    )
    if providers and prefixes:
        try:
            pm = ",".join("?" for _ in providers)
            pc = " OR ".join("t.title LIKE ?" for _ in prefixes)
            sql = f"""SELECT t.thread_id, t.title, t.created_at, t.updated_at,
                (SELECT COUNT(*) FROM orchestration_v2_projection_turn_items i WHERE i.thread_id = t.thread_id) AS item_count,
                (SELECT COALESCE(MAX(i.ordinal), -1) FROM orchestration_v2_projection_turn_items i WHERE i.thread_id = t.thread_id) AS max_ordinal,
                (SELECT i.payload_json FROM orchestration_v2_projection_turn_items i WHERE i.thread_id = t.thread_id ORDER BY i.ordinal DESC LIMIT 1) AS last_payload
                FROM orchestration_v2_projection_threads t
                WHERE t.archived_at IS NULL AND t.deleted_at IS NULL AND (t.provider_instance_id IN ({pm}) OR t.default_provider IN ({pm})) AND ({pc})"""
            for mr in con.execute(
                sql, providers + providers + [f"{p}%" for p in prefixes]
            ).fetchall():
                title, p = mr["title"] or "", json_dict(mr["last_payload"])
                inbox.append(
                    {
                        "threadId": mr["thread_id"],
                        "title": title,
                        "kind": "chat" if title.startswith("💬") else "item",
                        "createdAt": mr["created_at"],
                        "updatedAt": mr["updated_at"],
                        "itemCount": mr["item_count"],
                        "maxOrdinal": mr["max_ordinal"],
                        "lastPreview": str(p.get("text") or p.get("message") or "")
                        .replace("\n", " ")
                        .strip()[:180],
                    }
                )
        except (sqlite3.Error, ValueError, TypeError, KeyError) as exc:
            inbox_err = str(exc)
    return out, inbox, inbox_err


def _query_db_copy(db_path: pathlib.Path, cfg: dict) -> tuple[list[dict], list[dict], str | None]:
    with tempfile.TemporaryDirectory() as tmp_dir:
        dst = pathlib.Path(tmp_dir) / db_path.name
        shutil.copy2(db_path, dst)
        for suffix in ("-wal", "-shm"):
            if (side := pathlib.Path(f"{db_path}{suffix}")).exists():
                shutil.copy2(side, pathlib.Path(f"{dst}{suffix}"))
        con = sqlite3.connect(str(dst))
        try:
            con.row_factory = sqlite3.Row
            return _run_queries(con, cfg)
        finally:
            con.close()


def run_scan(cfg: dict) -> dict:
    result: dict = {"threads": [], "inboxRaw": []}
    db = (
        pathlib.Path(cfg["dbPath"]).expanduser()
        if cfg.get("dbPath")
        else pathlib.Path.home() / ".t3/userdata/statev2.sqlite"
    )
    if not db.exists():
        result["error"] = "statev2.sqlite not found"
    else:
        try:
            wal = pathlib.Path(f"{db}-wal")
            if wal.exists() and wal.stat().st_size > 0:
                out, inbox, inbox_err = _query_db_copy(db, cfg)
            else:
                con = None
                try:
                    con = sqlite3.connect(
                        f"file:{quote(str(db.resolve()), safe='/')}?mode=ro&immutable=1", uri=True
                    )
                    con.row_factory = sqlite3.Row
                    out, inbox, inbox_err = _run_queries(con, cfg)
                except sqlite3.Error:
                    if con is not None:
                        con.close()
                        con = None
                    out, inbox, inbox_err = _query_db_copy(db, cfg)
                finally:
                    if con is not None:
                        con.close()
            result["threads"] = out
            if inbox_err:
                result["inboxError"] = inbox_err
                result.pop("inboxRaw", None)
            else:
                result["inboxRaw"] = inbox
        except (sqlite3.Error, OSError, ValueError) as exc:
            result["error"] = str(exc)
            result.pop("inboxRaw", None)
    if cfg.get("scanGoogle"):
        result["googleSummary"] = _scan_google(
            cfg.get("googleSessionsDir"),
            cfg["dayStartIso"],
            cfg["cacheCutoffIso"],
            cfg["cooldownCutoffIso"],
            int(cfg.get("cooldownSecs") or DEFAULT_429_COOLDOWN_SECS),
        )
    return result


if __name__ == "__main__":
    print(json.dumps(run_scan(json.loads(sys.argv[1] if len(sys.argv) > 1 else "{}"))))
