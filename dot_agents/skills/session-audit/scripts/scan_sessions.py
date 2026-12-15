#!/usr/bin/env python3
"""Cross-harness local session transcript scanner (Python 3 stdlib only).

Scans 100% of matching sessions (full corpus or incremental delta of new
sessions and post-cutoff continuations) across:
  - ~/.gemini/*/brain/*/.system_generated/logs/transcript.jsonl
  - ~/.pi/agent/sessions/**/*.jsonl
  - ~/.claude/projects/**/*.jsonl
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

GOTCHA_RE = re.compile(
    r"(gotcha|caveat|pitfall|workaround|footgun|trap|root cause|traced to|"
    r"turns out|actually|instead of|fails when|quirk|blocked by|"
    r"permission denied|ssh_auth_sock|controlmaster|exit 255|"
    r"timed out|deadline_exceeded|already exists|not found|unrecognized|"
    r"sqlstate|deadlock|rate limit|429|resource_exhausted|quota|race|"
    r"broken|mismatch|ignored|overwritten|drifted|stale|home-manager|nix|flake)",
    re.IGNORECASE,
)

HOME_STR = str(Path.home())
HOME_PREFIX = HOME_STR.rstrip("/") + "/"
HOME_PATH_RE = re.compile(re.escape(HOME_PREFIX) + r"([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+){0,2})")
HOME_NORM_RE = re.compile(re.escape(HOME_STR) + r"(?=/|$|\s|'|\")")


def default_watermark_path() -> Path:
    xdg_state = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg_state).expanduser() if xdg_state else Path.home() / ".local" / "state"
    return base / "session-audit" / "watermark.json"


def parse_timestamp(raw: object) -> tuple[str, float] | None:
    """Parse an ISO-8601 string or numeric epoch (sec or ms) into (iso_utc, ts)."""
    if isinstance(raw, (int, float)):
        ts = float(raw)
        if ts > 1e12:
            ts /= 1000.0
        if ts <= 0:
            return None
        iso = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return iso, ts
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt_utc = dt.astimezone(timezone.utc)
            return dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), dt_utc.timestamp()
        except ValueError:
            try:
                ts = float(s)
                if ts > 1e12:
                    ts /= 1000.0
                iso = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                return iso, ts
            except ValueError:
                return None
    return None


def resolve_cutoff(full: bool, since: str, watermark_path: Path) -> tuple[str, float]:
    """Return (cutoff_iso, cutoff_ts) for the scan."""
    if full:
        return "", 0.0
    if since == "auto":
        if watermark_path.is_file():
            try:
                data = json.loads(watermark_path.read_text(encoding="utf-8"))
                parsed = parse_timestamp(data.get("last_audit_iso") or data.get("last_audit_ts"))
                if parsed is not None:
                    return parsed
            except (OSError, ValueError, TypeError):
                pass
        return "", 0.0
    parsed = parse_timestamp(since)
    if parsed is None:
        raise ValueError(
            f"Invalid --since value: {since!r} (use 'auto', ISO-8601, or unix epoch)"
        )
    return parsed


def normalize_error(msg: str) -> str:
    s = " ".join(msg.strip().split())
    if not s:
        return ""
    s = re.sub(
        r"^Created At: \S+ Completed At: \S+ Encountered error in step execution:\s*",
        "",
        s,
    )
    s = re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27}", "<UUID>", s, flags=re.IGNORECASE)
    s = re.sub(r"/task-\d+", "/task-<N>", s)
    s = HOME_NORM_RE.sub("~", s)
    s = re.sub(r"\b\d{6,}\b", "<NUM>", s)
    s = re.sub(r"StartTimeMs=\d+", "StartTimeMs=<N>", s)
    s = re.sub(r"at \[\d+:\d+\]", "at [<L>:<C>]", s)
    return s[:180]


def infer_project(text: str) -> str:
    for m in HOME_PATH_RE.finditer(text):
        rel = m.group(1)
        if rel.startswith("."):
            continue
        parts = rel.split("/")
        if len(parts) >= 3 and parts[0] in ("prjs", "projects", "work", "src", "repos"):
            return parts[2]
        if len(parts) >= 2 and parts[0] in ("projects", "src", "repos"):
            return parts[1]
        return parts[0]
    return "unknown"


def extract_text_blocks(val: object) -> str:
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        parts: list[str] = []
        for item in val:
            if isinstance(item, dict):
                if item.get("type") == "text" and isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item.get("content"), str):
                    parts.append(item["content"])
                elif isinstance(item.get("content"), list):
                    nested = extract_text_blocks(item["content"])
                    if nested:
                        parts.append(nested)
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    if isinstance(val, dict):
        return str(val.get("text") or val.get("content") or "")
    return ""


def load_gemini_db_meta(gemini_root: Path) -> dict[tuple[str, str], tuple[str, str, str]]:
    meta: dict[tuple[str, str], tuple[str, str, str]] = {}
    if not gemini_root.is_dir():
        return meta
    for entry in sorted(gemini_root.iterdir()):
        if not entry.is_dir():
            continue
        db = entry / "conversation_summaries.db"
        if not db.is_file():
            continue
        try:
            conn = sqlite3.connect(str(db))
            for cid, title, ws, parent in conn.execute(
                "SELECT conversation_id, title, workspace_uris, parent_conversation_id "
                "FROM conversation_summaries"
            ):
                meta[(entry.name, cid)] = (title or "", ws or "", parent or "")
            conn.close()
        except sqlite3.Error:
            pass
    return meta


def list_session_jobs(cutoff_ts: float) -> list[tuple[str, str, str, str, float]]:
    """Return list of (harness, store, sid, path, cutoff_ts) for matching files."""
    home = Path.home()
    jobs: list[tuple[str, str, str, str, float]] = []

    gemini_root = home / ".gemini"
    if gemini_root.is_dir():
        for store_dir in sorted(gemini_root.iterdir()):
            if not store_dir.is_dir():
                continue
            brain_dir = store_dir / "brain"
            if not brain_dir.is_dir():
                continue
            try:
                with os.scandir(brain_dir) as it:
                    for entry in it:
                        if not entry.is_dir():
                            continue
                        tp = Path(entry.path) / ".system_generated" / "logs" / "transcript.jsonl"
                        try:
                            if tp.is_file() and (
                                cutoff_ts <= 0 or tp.stat().st_mtime > cutoff_ts
                            ):
                                jobs.append(
                                    ("gemini", store_dir.name, entry.name, str(tp), cutoff_ts)
                                )
                        except OSError:
                            continue
            except OSError:
                continue

    pi_base = home / ".pi" / "agent" / "sessions"
    if pi_base.is_dir():
        for root, _, files in os.walk(pi_base):
            for fn in files:
                if not fn.endswith(".jsonl"):
                    continue
                fp = os.path.join(root, fn)
                try:
                    if cutoff_ts <= 0 or os.stat(fp).st_mtime > cutoff_ts:
                        jobs.append(("pi", "pi", Path(fp).stem, fp, cutoff_ts))
                except OSError:
                    continue

    claude_base = home / ".claude" / "projects"
    if claude_base.is_dir():
        for root, _, files in os.walk(claude_base):
            for fn in files:
                if not fn.endswith(".jsonl"):
                    continue
                fp = os.path.join(root, fn)
                try:
                    if cutoff_ts <= 0 or os.stat(fp).st_mtime > cutoff_ts:
                        jobs.append(("claude", "claude", Path(fp).stem, fp, cutoff_ts))
                except OSError:
                    continue

    return jobs


def scan_gemini_file(store: str, sid: str, path: str, cutoff_ts: float) -> dict:
    errs: list[str] = []
    cmd_fails: list[str] = []
    gotchas: list[str] = []
    user_msgs: list[tuple[str, str]] = []
    skills_used: Counter[str] = Counter()
    proj_hint = ""
    first_ts = ""
    last_ts = ""
    total_steps = 0
    new_steps = 0
    seen_before_cutoff = False
    in_delta = cutoff_ts <= 0
    is_automated = "no-mistakes" in store

    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            total_steps += 1
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue

            parsed_ts = parse_timestamp(obj.get("created_at"))
            ts_iso = ""
            if parsed_ts is not None:
                ts_iso, ts_epoch = parsed_ts
                if not first_ts:
                    first_ts = ts_iso
                last_ts = ts_iso
                if cutoff_ts > 0 and ts_epoch <= cutoff_ts:
                    seen_before_cutoff = True
                    in_delta = False
                    cpre = obj.get("content") or ""
                    if not proj_hint and isinstance(cpre, str) and HOME_PREFIX in cpre:
                        cand = infer_project(cpre)
                        if cand != "unknown":
                            proj_hint = cand
                    continue
                in_delta = True
            elif not in_delta:
                continue

            new_steps += 1
            typ = obj.get("type") or ""
            status = obj.get("status") or ""
            src = obj.get("source") or ""
            content = obj.get("content") or ""
            if isinstance(content, list):
                content = " ".join(str(x) for x in content)
            elif not isinstance(content, str):
                content = str(content)

            if not proj_hint and HOME_PREFIX in content:
                cand = infer_project(content)
                if cand != "unknown":
                    proj_hint = cand

            for tc in obj.get("tool_calls") or []:
                if isinstance(tc, dict):
                    args_str = str(tc.get("args") or "")
                    if "SKILL.md" in args_str:
                        m = re.search(r"/([^/]+)/SKILL\.md", args_str)
                        if m:
                            skills_used[m.group(1)] += 1
                    if not proj_hint and HOME_PREFIX in args_str:
                        cand = infer_project(args_str)
                        if cand != "unknown":
                            proj_hint = cand

            if typ == "ERROR_MESSAGE" or status == "ERROR":
                ne = normalize_error(content)
                if ne:
                    errs.append(ne)
            elif typ == "GENERIC" and "Command exited with code " in content:
                m = re.search(r"Command exited with code ([1-9]\d*)", content)
                if m:
                    tail_lines = [
                        ln.strip()
                        for ln in content.splitlines()
                        if ln.strip()
                        and not ln.startswith(
                            ("Created At:", "Completed At:", "Command exited", "Command output:")
                        )
                    ]
                    tail = tail_lines[-1] if tail_lines else f"exit {m.group(1)}"
                    cmd_fails.append(f"exit={m.group(1)} | {normalize_error(tail)}")

            if typ == "USER_INPUT" and not is_automated:
                clean = content
                if "<USER_REQUEST>" in clean:
                    clean = clean.split("<USER_REQUEST>", 1)[1].split("</USER_REQUEST>", 1)[0]
                clean = " ".join(clean.split()).strip()
                if clean:
                    user_msgs.append((ts_iso, f"[{src}] {clean[:400]}"))
            elif typ == "PLANNER_RESPONSE":
                for ln in content.splitlines():
                    s = ln.strip()
                    if 25 < len(s) < 350 and GOTCHA_RE.search(s) and len(gotchas) < 12:
                        gotchas.append(f"[{ts_iso}] {s}")

    kind = "continuation" if seen_before_cutoff else "new"
    return {
        "store": store,
        "sid": sid,
        "kind": kind,
        "project": proj_hint or "unknown",
        "first_ts": first_ts,
        "last_ts": last_ts,
        "total_steps": total_steps,
        "new_steps": new_steps,
        "errs": set(errs),
        "cmd_fails": set(cmd_fails),
        "gotchas": gotchas,
        "user_msgs": user_msgs,
        "skills_used": skills_used,
    }


def scan_pi_file(sid: str, path: str, cutoff_ts: float) -> dict:
    p = Path(path)
    parent = p.parent.name
    is_nm = ".no-mistakes-worktrees" in path or "no-mistakes" in parent
    proj = infer_project(path.replace("--", "/").replace("-", "/"))
    if proj == "unknown":
        proj = parent[:50]

    errs: list[str] = []
    gotchas: list[str] = []
    user_msgs: list[tuple[str, str]] = []
    skills_used: Counter[str] = Counter()
    first_ts = ""
    last_ts = ""
    total_steps = 0
    new_steps = 0
    seen_before_cutoff = False
    in_delta = cutoff_ts <= 0

    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            total_steps += 1
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue

            cwd = obj.get("cwd")
            if isinstance(cwd, str) and cwd:
                cproj = infer_project(cwd)
                if cproj != "unknown":
                    proj = cproj

            parsed_ts = parse_timestamp(obj.get("timestamp"))
            ts_iso = ""
            if parsed_ts is not None:
                ts_iso, ts_epoch = parsed_ts
                if not first_ts:
                    first_ts = ts_iso
                last_ts = ts_iso
                if cutoff_ts > 0 and ts_epoch <= cutoff_ts:
                    seen_before_cutoff = True
                    in_delta = False
                    continue
                in_delta = True
            else:
                if not in_delta and seen_before_cutoff:
                    continue
                in_delta = True

            new_steps += 1
            msg = obj.get("message") if obj.get("type") == "message" else None
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")
            txt = extract_text_blocks(msg.get("content"))
            if "SKILL.md" in txt:
                for m in re.finditer(r"/([^/\s]+)/SKILL\.md", txt):
                    skills_used[m.group(1)] += 1
            if msg.get("isError") or (
                role == "toolResult" and re.search(r"Command exited with code [1-9]", txt)
            ):
                ne = normalize_error(txt)
                if ne:
                    errs.append(ne)
            if role == "user" and not is_nm:
                clean = " ".join(txt.split()).strip()
                if clean:
                    user_msgs.append((ts_iso, clean[:400]))
            elif role == "assistant":
                for ln in txt.splitlines():
                    s = ln.strip()
                    if 25 < len(s) < 350 and GOTCHA_RE.search(s) and len(gotchas) < 8:
                        gotchas.append(f"[{ts_iso}] {s}")

    kind = "continuation" if seen_before_cutoff else "new"
    return {
        "store": "pi-nm" if is_nm else "pi",
        "sid": sid,
        "kind": kind,
        "project": proj,
        "first_ts": first_ts,
        "last_ts": last_ts,
        "total_steps": total_steps,
        "new_steps": new_steps,
        "errs": set(errs),
        "cmd_fails": set(),
        "gotchas": gotchas,
        "user_msgs": user_msgs,
        "skills_used": skills_used,
    }


def scan_claude_file(sid: str, path: str, cutoff_ts: float) -> dict:
    p = Path(path)
    parent = p.parent.name
    is_nm = ".no-mistakes-worktrees" in path or "no-mistakes" in parent
    proj = infer_project(parent.replace("-", "/"))
    if proj == "unknown":
        proj = parent[:50]

    errs: list[str] = []
    gotchas: list[str] = []
    user_msgs: list[tuple[str, str]] = []
    skills_used: Counter[str] = Counter()
    first_ts = ""
    last_ts = ""
    total_steps = 0
    new_steps = 0
    seen_before_cutoff = False
    in_delta = cutoff_ts <= 0

    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            total_steps += 1
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue

            cwd = obj.get("cwd")
            if isinstance(cwd, str) and cwd:
                cproj = infer_project(cwd)
                if cproj != "unknown":
                    proj = cproj

            parsed_ts = parse_timestamp(obj.get("timestamp"))
            ts_iso = ""
            if parsed_ts is not None:
                ts_iso, ts_epoch = parsed_ts
                if not first_ts:
                    first_ts = ts_iso
                last_ts = ts_iso
                if cutoff_ts > 0 and ts_epoch <= cutoff_ts:
                    seen_before_cutoff = True
                    in_delta = False
                    continue
                in_delta = True
            else:
                if not in_delta and seen_before_cutoff:
                    continue
                in_delta = True

            new_steps += 1
            msg = obj.get("message")
            if not isinstance(msg, dict):
                continue
            role = msg.get("role") or obj.get("type")
            content = msg.get("content")
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "tool_use":
                        inp_str = str(block.get("input") or "")
                        if "SKILL.md" in inp_str:
                            for m in re.finditer(r"/([^/\s]+)/SKILL\.md", inp_str):
                                skills_used[m.group(1)] += 1
                    elif btype == "tool_result" and block.get("is_error"):
                        ne = normalize_error(extract_text_blocks(block.get("content")))
                        if ne:
                            errs.append(ne)

            txt = extract_text_blocks(content)
            if "SKILL.md" in txt:
                for m in re.finditer(r"/([^/\s]+)/SKILL\.md", txt):
                    skills_used[m.group(1)] += 1
            if role == "user" and not is_nm and not obj.get("isMeta"):
                clean = " ".join(txt.split()).strip()
                if clean:
                    user_msgs.append((ts_iso, clean[:400]))
            elif role == "assistant":
                for ln in txt.splitlines():
                    s = ln.strip()
                    if 25 < len(s) < 350 and GOTCHA_RE.search(s) and len(gotchas) < 8:
                        gotchas.append(f"[{ts_iso}] {s}")

    kind = "continuation" if seen_before_cutoff else "new"
    return {
        "store": "claude-nm" if is_nm else "claude",
        "sid": sid,
        "kind": kind,
        "project": proj,
        "first_ts": first_ts,
        "last_ts": last_ts,
        "total_steps": total_steps,
        "new_steps": new_steps,
        "errs": set(errs),
        "cmd_fails": set(),
        "gotchas": gotchas,
        "user_msgs": user_msgs,
        "skills_used": skills_used,
    }


def worker(job: tuple[str, str, str, str, float]) -> dict:
    harness, store, sid, path, cutoff_ts = job
    if harness == "pi":
        return scan_pi_file(sid, path, cutoff_ts)
    if harness == "claude":
        return scan_claude_file(sid, path, cutoff_ts)
    return scan_gemini_file(store, sid, path, cutoff_ts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--full",
        action="store_true",
        help="Scan the entire local transcript corpus (ignores watermark)",
    )
    parser.add_argument(
        "--since",
        default="auto",
        help="Cutoff timestamp ('auto' uses watermark if present, or ISO-8601 / unix epoch)",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        required=True,
        help="Directory to write summary.txt, root_user_inputs.txt, gotchas_by_project.txt, and sessions_inventory.json",
    )
    parser.add_argument(
        "--watermark-file",
        type=Path,
        default=default_watermark_path(),
        help="Path to the incremental audit watermark JSON file",
    )
    parser.add_argument(
        "--save-watermark",
        action="store_true",
        help="Update the watermark file with the scan start timestamp after completion",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=min(16, os.cpu_count() or 8),
        help="Number of worker processes (default: min(16, cpu_count))",
    )
    args = parser.parse_args(argv)

    try:
        cutoff_iso, cutoff_ts = resolve_cutoff(args.full, args.since, args.watermark_file)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    scan_start = datetime.now(timezone.utc)
    scan_start_iso = scan_start.strftime("%Y-%m-%dT%H:%M:%SZ")
    scan_start_ts = scan_start.timestamp()

    out_dir = args.out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    meta = load_gemini_db_meta(Path.home() / ".gemini")
    jobs = list_session_jobs(cutoff_ts)
    scope_label = f"since {cutoff_iso}" if cutoff_ts > 0 else "full corpus"
    print(f"Scanning {len(jobs)} candidate sessions ({scope_label})...", flush=True)

    results: list[dict] = []
    if jobs:
        max_workers = max(1, min(args.workers, len(jobs)))
        with ProcessPoolExecutor(max_workers=max_workers) as pool:
            for r in pool.map(worker, jobs, chunksize=16):
                if r["new_steps"] > 0:
                    results.append(r)

    counts: Counter[str] = Counter()
    steps_sum: Counter[str] = Counter()
    err_counts: dict[str, Counter[str]] = defaultdict(Counter)
    err_projs: dict[str, set[str]] = defaultdict(set)
    cmd_counts: dict[str, Counter[str]] = defaultdict(Counter)
    cmd_projs: dict[str, set[str]] = defaultdict(set)
    skills_total: Counter[str] = Counter()

    root_user_records: list[dict] = []
    gotcha_records: dict[str, list[str]] = defaultdict(list)
    inventory: list[dict] = []

    for r in results:
        store = r["store"]
        sid = r["sid"]
        title, ws, parent = meta.get((store, sid), ("", "", ""))
        is_sub = bool(parent)
        bucket = f"{store}:{'subagent' if is_sub else 'root'}:{r['kind']}"
        counts[bucket] += 1
        steps_sum[bucket] += r["new_steps"]

        proj = r["project"]
        if proj == "unknown" and ws:
            cand = infer_project(ws)
            if cand != "unknown":
                proj = cand

        err_bucket = f"{store}-{'sub' if is_sub else 'root'}"
        for e in r["errs"]:
            err_counts[err_bucket][e] += 1
            err_projs[e].add(proj)
        for c in r["cmd_fails"]:
            cmd_counts[err_bucket][c] += 1
            cmd_projs[c].add(proj)
        skills_total.update(r["skills_used"])

        inventory.append(
            {
                "store": store,
                "sid": sid,
                "kind": r["kind"],
                "is_subagent": is_sub,
                "project": proj,
                "title": title,
                "first_ts": r["first_ts"],
                "last_ts": r["last_ts"],
                "total_steps": r["total_steps"],
                "new_steps": r["new_steps"],
            }
        )

        if r["user_msgs"] and not is_sub:
            root_user_records.append(
                {
                    "store": store,
                    "sid": sid,
                    "kind": r["kind"],
                    "project": proj,
                    "title": title,
                    "new_steps": r["new_steps"],
                    "msgs": r["user_msgs"],
                }
            )

        for g in r["gotchas"]:
            gotcha_records[proj].append(
                f"[{store}:{'sub' if is_sub else 'root'}:{r['kind']}:{sid[:8]}] {g}"
            )

    with (out_dir / "summary.txt").open("w", encoding="utf-8") as f:
        f.write(f"=== SESSION AUDIT COVERAGE ({scope_label}) ===\n")
        for b in sorted(counts):
            f.write(f"  {b}: {counts[b]} sessions, {steps_sum[b]} new steps\n")
        f.write(
            f"\nTotal active sessions: {sum(counts.values())}, "
            f"total new steps: {sum(steps_sum.values())}\n"
        )

        f.write("\n=== TOP SKILLS READ ===\n")
        for sk, cnt in skills_total.most_common(40):
            f.write(f"  {cnt:4d}  {sk}\n")

        f.write("\n=== TOP SESSION-DEDUP ERRORS PER BUCKET (TOP 35 EACH) ===\n")
        for b in sorted(err_counts):
            f.write(f"\n--- {b} ---\n")
            for e, cnt in err_counts[b].most_common(35):
                projs = ",".join(sorted(err_projs[e])[:5])
                f.write(f"  {cnt:4d} sessions | projs=[{projs}] | {e}\n")

        f.write("\n=== TOP COMMAND FAILURES PER BUCKET (TOP 35 EACH) ===\n")
        for b in sorted(cmd_counts):
            f.write(f"\n--- {b} ---\n")
            for c, cnt in cmd_counts[b].most_common(35):
                projs = ",".join(sorted(cmd_projs[c])[:5])
                f.write(f"  {cnt:4d} sessions | projs=[{projs}] | {c}\n")

    with (out_dir / "root_user_inputs.txt").open("w", encoding="utf-8") as f:
        for rec in sorted(
            root_user_records, key=lambda x: (x["store"], x["kind"], -x["new_steps"])
        ):
            f.write(
                f"\n=== [{rec['store']}:{rec['kind']}] {rec['sid']} | "
                f"proj={rec['project']} | new_steps={rec['new_steps']} | "
                f"title={rec['title']} ===\n"
            )
            for ts, msg in rec["msgs"]:
                f.write(f"  [{ts}] {msg}\n")

    with (out_dir / "gotchas_by_project.txt").open("w", encoding="utf-8") as f:
        for proj in sorted(gotcha_records, key=lambda k: -len(gotcha_records[k])):
            f.write(f"\n=== PROJECT: {proj} ({len(gotcha_records[proj])} lines) ===\n")
            for line in gotcha_records[proj][:80]:
                f.write(f"  {line}\n")

    with (out_dir / "sessions_inventory.json").open("w", encoding="utf-8") as f:
        json.dump(inventory, f, indent=2)

    if args.save_watermark:
        wm_path = args.watermark_file.expanduser().resolve()
        wm_path.parent.mkdir(parents=True, exist_ok=True)
        wm_payload = {
            "last_audit_iso": scan_start_iso,
            "last_audit_ts": scan_start_ts,
            "sessions_scanned": sum(counts.values()),
            "new_steps": sum(steps_sum.values()),
        }
        wm_path.write_text(json.dumps(wm_payload, indent=2) + "\n", encoding="utf-8")
        print(f"Saved watermark to {wm_path} ({scan_start_iso})", flush=True)

    print(
        f"Done: {sum(counts.values())} sessions, {sum(steps_sum.values())} steps -> {out_dir}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
