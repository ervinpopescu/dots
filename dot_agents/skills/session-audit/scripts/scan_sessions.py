#!/usr/bin/env python3
"""Cross-harness local session transcript scanner (Python 3 stdlib only).

Scans 100% of matching sessions (full corpus or incremental delta of new
sessions and post-cutoff continuations) across:
  - ~/.gemini/*/brain/*/.system_generated/logs/transcript.jsonl
  - ~/.t3/userdata/providers/antigravity/*/antigravity-acp/brain/*/.system_generated/logs/transcript.jsonl
  - ~/.pi/agent/sessions/**/*.jsonl
  - ~/.claude/projects/**/*.jsonl
  - ~/.codex/sessions/**/*.jsonl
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
HOME_PATH_RE = re.compile(re.escape(HOME_PREFIX) + r"([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+){0,6})")
HOME_NORM_RE = re.compile(re.escape(HOME_STR) + r"(?=/|$|\s|'|\")")

ERR_PREFIX_RE = re.compile(
    r"^Created At: \S+ Completed At: \S+ Encountered error in step execution:\s*"
)
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f-]{27}", re.IGNORECASE)
TASK_ID_RE = re.compile(r"/task-\d+")
LONG_NUM_RE = re.compile(r"\b\d{6,}\b")
START_MS_RE = re.compile(r"StartTimeMs=\d+")
LOC_RE = re.compile(r"at \[\d+:\d+\]")
SKILL_PATH_RE = re.compile(r"/([^/\s]+)/SKILL\.md")
CMD_EXIT_RE = re.compile(r"(?:Command|Process) exited with code ([1-9]\d*)")
TAG_STRIP_RE = re.compile(
    r"<(t3_code_instructions|runtime_info|ADDITIONAL_METADATA)>.*?</\1>",
    re.DOTALL,
)
CITATIONS_RE = re.compile(r"<assistant_citations>(.*?)</assistant_citations>", re.DOTALL)
QUOTE_PLACEHOLDER_RE = re.compile(r"\[assistant-quote-\d+\]")
T3_FEEDBACK_RE = re.compile(r"`t3_feedback`.*", re.DOTALL)


def default_watermark_path() -> Path:
    xdg_state = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg_state).expanduser() if xdg_state else Path.home() / ".local" / "state"
    return base / "session-audit" / "watermark.json"


def parse_timestamp(raw: object) -> tuple[str, float] | None:
    """Parse an ISO-8601 string or numeric epoch (sec or ms) into (iso_utc, ts)."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        ts = float(raw)
        if ts > 1e12:
            ts /= 1000.0
        if ts <= 0:
            return None
        try:
            iso = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OverflowError, OSError, ValueError):
            return None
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
                return parse_timestamp(float(s))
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
    s = ERR_PREFIX_RE.sub("", s)
    s = UUID_RE.sub("<UUID>", s)
    s = TASK_ID_RE.sub("/task-<N>", s)
    s = HOME_NORM_RE.sub("~", s)
    s = LONG_NUM_RE.sub("<NUM>", s)
    s = START_MS_RE.sub("StartTimeMs=<N>", s)
    s = LOC_RE.sub("at [<L>:<C>]", s)
    return s[:180]


def infer_project(text: str) -> str:
    for m in HOME_PATH_RE.finditer(text):
        parts = m.group(1).split("/")
        match parts:
            case ["Desktop", "Programming", "mine", "worktrees", repo, *_]:
                return repo
            case ["Desktop", "Programming", "cloned", _, "projects", repo, *_]:
                return repo
            case ["Desktop", "Programming", _, repo, *_]:
                return repo
            case [".t3", "worktrees", repo, *_] | [".treehouse", _, _, repo, *_]:
                return repo
            case ["prjs" | "Documents" | "Desktop", repo, *_]:
                return repo
            case ["projects" | "work" | "src" | "repos", _, repo, *_]:
                return repo
            case ["projects" | "src" | "repos", repo]:
                return repo
        if not parts[0].startswith("."):
            return parts[0]
    return "unknown"


# Only match known envelopes at the start. Keep human discussion of notices.
AUTOMATED_PREFIXES = (
    "<pi_subagents_notice ",
    "[pi-loop] Monitor #",
    "[pi-loop] Loop #",
    "\u2063FIRSTMATE_OP: ",
    ": Firstmate instruction waiting: ",
    "Inspect subagent updates above. Answer pending supervisor requests within your authority.",
    "The conversation history before this point was compacted into the following summary:",
    "<task-notification>",
    "<local-command-stdout>",
    "<command-name>",
    '<skill name="',
    "[T3 Code:",
    "The thread you launched,",
    "Delegated task ",
    "Update on pull request ",
    "This session is being continued from a previous conversation",
    "Tool loaded.",
    "<system-reminder>",
    "Base directory for this skill:",
    "[The following is the system prompt of the pi session",
    "[The pi session's system prompt has changed.",
    "Late tool delivery:",
    "Content of urn:pi-bridge:",
    "Note: Stop on this thread also stopped these delegated tasks",
    "Continue where you left off. Your last turn was cut short",
)


def _extract_citation_comments(raw_block: str) -> list[str]:
    start = raw_block.find("[")
    end = raw_block.rfind("]")
    if start == -1 or end <= start:
        return []
    try:
        items = json.loads(raw_block[start : end + 1])
    except ValueError:
        return []
    comments: list[str] = []
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            cit = item.get("citation")
            if isinstance(cit, dict):
                comment = cit.get("comment")
                if isinstance(comment, str) and comment.strip():
                    comments.append(comment.strip())
    return comments


def _clean_user_prompt(raw: str) -> str:
    text = raw
    if "<USER_REQUEST>" in text:
        text = text.split("<USER_REQUEST>", 1)[1].split("</USER_REQUEST>", 1)[0]
    text = TAG_STRIP_RE.sub("", text)
    text = T3_FEEDBACK_RE.sub("", text).strip()
    if "<user_request>" in text:
        text = text.split("<user_request>", 1)[1].split("</user_request>", 1)[0].strip()

    if text.startswith("Context handoff ("):
        marker = "User message:"
        idx = text.rfind(marker)
        if idx == -1:
            return ""
        text = text[idx + len(marker) :].strip()

    if "<assistant_citations>" in text:
        comments: list[str] = []
        for m in CITATIONS_RE.finditer(text):
            comments.extend(_extract_citation_comments(m.group(1)))
        prefix = QUOTE_PLACEHOLDER_RE.sub("", CITATIONS_RE.sub("", text)).strip()
        parts = [p for p in (prefix, *comments) if p]
        text = " | ".join(parts)

    clean = " ".join(text.split()).strip()
    if not clean or clean.startswith(AUTOMATED_PREFIXES):
        return ""
    return clean[:400]


def claude_mirror_ids(path: Path) -> set[str]:
    """Suppress duplicate events only when a mirror has a matching primary log."""
    if "remote-control" not in path.parts:
        return set()
    mirror = next(d for d in path.parents if d.name == "remote-control")
    primary = mirror.parent.parent / path.relative_to(mirror)
    try:
        with primary.open(encoding="utf-8", errors="replace") as f:
            return {obj["uuid"] for line in f if (obj := json.loads(line)).get("uuid")}
    except (OSError, ValueError):
        # A partial or inaccessible primary must never hide mirror-only events.
        return set()


def extract_text_blocks(val: object, *, skip_tool_results: bool = False) -> str:
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        parts: list[str] = []
        for item in val:
            if isinstance(item, dict):
                if skip_tool_results and item.get("type") == "tool_result":
                    continue
                if item.get("type") in ("text", "input_text", "output_text") and isinstance(
                    item.get("text"), str
                ):
                    parts.append(item["text"])
                elif not skip_tool_results and isinstance(item.get("content"), str):
                    parts.append(item["content"])
                elif not skip_tool_results and isinstance(item.get("content"), list):
                    nested = extract_text_blocks(item["content"])
                    if nested:
                        parts.append(nested)
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    if isinstance(val, dict):
        if skip_tool_results and val.get("type") == "tool_result":
            return ""
        return str(val.get("text") or ("" if skip_tool_results else val.get("content") or ""))
    return ""


def _collect_gotchas(text: str, ts_iso: str, gotchas: list[str], limit: int) -> None:
    if len(gotchas) >= limit:
        return
    for ln in text.splitlines():
        s = ln.strip()
        if 25 < len(s) < 350 and GOTCHA_RE.search(s):
            gotchas.append(f"[{ts_iso}] {s}")
            if len(gotchas) >= limit:
                return


def _read_gemini_db(
    store_name: str, db: Path, meta: dict[tuple[str, str], tuple[str, str, str]]
) -> None:
    if not db.is_file():
        return
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        for cid, title, ws, parent in conn.execute(
            "SELECT conversation_id, title, workspace_uris, parent_conversation_id "
            "FROM conversation_summaries"
        ):
            meta[(store_name, cid)] = (title or "", ws or "", parent or "")
    except sqlite3.Error:
        pass
    finally:
        if conn is not None:
            conn.close()


def load_gemini_db_meta(
    gemini_root: Path, t3_agy_root: Path | None = None
) -> dict[tuple[str, str], tuple[str, str, str]]:
    meta: dict[tuple[str, str], tuple[str, str, str]] = {}
    if gemini_root.is_dir():
        for entry in sorted(gemini_root.iterdir()):
            if entry.is_dir():
                _read_gemini_db(entry.name, entry / "conversation_summaries.db", meta)
    if t3_agy_root is not None and t3_agy_root.is_dir():
        for entry in sorted(t3_agy_root.iterdir()):
            acp = entry / "antigravity-acp"
            if acp.is_dir():
                _read_gemini_db("t3-antigravity", acp / "conversation_summaries.db", meta)
    return meta


def _walk_jsonl(
    base: Path, harness: str, cutoff_ts: float
) -> list[tuple[str, str, str, str, float]]:
    jobs: list[tuple[str, str, str, str, float]] = []
    if not base.is_dir():
        return jobs
    for root, _, files in os.walk(base):
        for fn in files:
            if not fn.endswith(".jsonl"):
                continue
            fp = os.path.join(root, fn)
            try:
                if cutoff_ts <= 0 or os.stat(fp).st_mtime > cutoff_ts:
                    p = Path(fp)
                    if harness == "pi" and p.name == "session.jsonl":
                        sid = (
                            p.parent.parent.name
                            if p.parent.name.startswith("run-")
                            else p.parent.name
                        )
                    else:
                        sid = p.stem
                    jobs.append((harness, harness, sid, fp, cutoff_ts))
            except OSError:
                continue
    return jobs


def _collect_gemini_brain_jobs(
    store_name: str, brain_dir: Path, cutoff_ts: float
) -> list[tuple[str, str, str, str, float]]:
    jobs: list[tuple[str, str, str, str, float]] = []
    if not brain_dir.is_dir():
        return jobs
    try:
        with os.scandir(brain_dir) as it:
            for entry in it:
                if not entry.is_dir():
                    continue
                tp = Path(entry.path) / ".system_generated" / "logs" / "transcript.jsonl"
                try:
                    if tp.is_file() and (cutoff_ts <= 0 or tp.stat().st_mtime > cutoff_ts):
                        jobs.append(("gemini", store_name, entry.name, str(tp), cutoff_ts))
                except OSError:
                    continue
    except OSError:
        pass
    return jobs


def list_session_jobs(cutoff_ts: float) -> list[tuple[str, str, str, str, float]]:
    """Return list of (harness, store, sid, path, cutoff_ts) for matching files."""
    home = Path.home()
    jobs: list[tuple[str, str, str, str, float]] = []

    gemini_root = home / ".gemini"
    if gemini_root.is_dir():
        for store_dir in sorted(gemini_root.iterdir()):
            if store_dir.is_dir():
                jobs.extend(
                    _collect_gemini_brain_jobs(store_dir.name, store_dir / "brain", cutoff_ts)
                )

    t3_agy_root = home / ".t3" / "userdata" / "providers" / "antigravity"
    if t3_agy_root.is_dir():
        for prov_dir in sorted(t3_agy_root.iterdir()):
            if prov_dir.is_dir():
                jobs.extend(
                    _collect_gemini_brain_jobs(
                        "t3-antigravity", prov_dir / "antigravity-acp" / "brain", cutoff_ts
                    )
                )

    jobs.extend(_walk_jsonl(home / ".pi" / "agent" / "sessions", "pi", cutoff_ts))
    jobs.extend(_walk_jsonl(home / ".claude" / "projects", "claude", cutoff_ts))
    jobs.extend(_walk_jsonl(home / ".codex" / "sessions", "codex", cutoff_ts))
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
                        m = SKILL_PATH_RE.search(args_str)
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
                m = CMD_EXIT_RE.search(content)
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
                clean = _clean_user_prompt(content)
                if clean:
                    user_msgs.append((ts_iso, f"[{src}] {clean}"))
            elif typ == "PLANNER_RESPONSE":
                _collect_gotchas(content, ts_iso, gotchas, limit=12)

    return {
        "store": store,
        "sid": sid,
        "kind": "continuation" if seen_before_cutoff else "new",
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


def scan_jsonl_session(harness: str, sid: str, path: str, cutoff_ts: float) -> dict:
    """Scan a Pi or Claude Code JSONL transcript."""
    p = Path(path)
    is_sub = (harness == "pi" and p.name == "session.jsonl") or (
        harness == "claude" and p.parent.name == "subagents"
    )
    mirrored_ids = claude_mirror_ids(p) if harness == "claude" else set()
    is_nm = ".no-mistakes-worktrees" in path or "no-mistakes" in path
    # The storage directory can itself live inside a different checkout.
    # Decode only the workspace segment. An explicit cwd below takes priority.
    workspace = p.parent.name
    if harness == "pi":
        workspace = next(
            (part for part in p.parts if part.startswith("--") and part.endswith("--")),
            workspace,
        )
    elif "projects" in p.parts:
        workspace = p.parts[p.parts.index("projects") + 1]
    hint = workspace.replace("--", "/").replace("-", "/")
    proj = infer_project(hint)
    if proj == "unknown":
        proj = workspace[:50]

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

            if mirrored_ids:
                if obj.get("uuid") in mirrored_ids:
                    continue
                # Mirror bookkeeping alone must not create another active session.
                if "message" not in obj and "uuid" not in obj:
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
            elif not in_delta:
                continue

            new_steps += 1
            msg = obj.get("message")
            if harness == "pi" and obj.get("type") != "message":
                continue
            if not isinstance(msg, dict):
                continue

            role = msg.get("role") or (obj.get("type") if harness == "claude" else None)
            content = msg.get("content")

            if harness == "claude" and isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "tool_use":
                        inp_str = str(block.get("input") or "")
                        if "SKILL.md" in inp_str:
                            for m in SKILL_PATH_RE.finditer(inp_str):
                                skills_used[m.group(1)] += 1
                    elif btype == "tool_result" and block.get("is_error"):
                        ne = normalize_error(extract_text_blocks(block.get("content")))
                        if ne:
                            errs.append(ne)

            txt = extract_text_blocks(content, skip_tool_results=(harness == "claude"))
            if "SKILL.md" in txt:
                for m in SKILL_PATH_RE.finditer(txt):
                    skills_used[m.group(1)] += 1

            if harness == "pi" and (
                msg.get("isError") or (role == "toolResult" and CMD_EXIT_RE.search(txt))
            ):
                ne = normalize_error(txt)
                if ne:
                    errs.append(ne)

            if role == "user" and not is_nm and not obj.get("isMeta"):
                clean = _clean_user_prompt(txt)
                if clean:
                    user_msgs.append((ts_iso, clean))
            elif role == "assistant":
                _collect_gotchas(txt, ts_iso, gotchas, limit=8)

    return {
        "store": f"{harness}-nm" if is_nm else harness,
        "sid": sid,
        "kind": "continuation" if seen_before_cutoff else "new",
        "is_subagent": is_sub,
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


def scan_codex_session(sid: str, path: str, cutoff_ts: float) -> dict:
    """Scan a Codex CLI rollout JSONL transcript."""
    proj = "unknown"
    is_sub = False
    is_nm = ".no-mistakes-worktrees" in path or "no-mistakes" in path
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

            otype = obj.get("type") or ""
            pl = obj.get("payload")
            pl_dict = pl if isinstance(pl, dict) else {}

            if otype in ("session_meta", "turn_context"):
                cwd = pl_dict.get("cwd")
                if isinstance(cwd, str) and cwd:
                    cproj = infer_project(cwd)
                    if cproj != "unknown":
                        proj = cproj
                if otype == "session_meta":
                    src = pl_dict.get("source")
                    if (
                        isinstance(src, dict)
                        or (isinstance(src, str) and "subagent" in src.lower())
                        or bool(pl_dict.get("parent_thread_id"))
                    ):
                        is_sub = True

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
            elif not in_delta:
                continue

            new_steps += 1
            ptype = pl_dict.get("type") or ""

            if otype == "event_msg" and not is_nm:
                raw_user = ""
                if ptype == "user_message" and isinstance(pl_dict.get("message"), str):
                    raw_user = pl_dict["message"]
                elif ptype == "item_completed":
                    item = pl_dict.get("item")
                    if isinstance(item, dict) and item.get("type") == "UserMessage":
                        raw_user = extract_text_blocks(item.get("content"))
                if raw_user:
                    clean = _clean_user_prompt(raw_user)
                    if clean:
                        user_msgs.append((ts_iso, clean))
            elif otype == "response_item":
                if ptype == "message":
                    role = pl_dict.get("role")
                    txt = extract_text_blocks(pl_dict.get("content"))
                    if "SKILL.md" in txt:
                        for m in SKILL_PATH_RE.finditer(txt):
                            skills_used[m.group(1)] += 1
                    if role == "assistant":
                        _collect_gotchas(txt, ts_iso, gotchas, limit=8)
                elif ptype in ("custom_tool_call", "function_call"):
                    arg_str = str(pl_dict.get("input") or pl_dict.get("arguments") or "")
                    if "SKILL.md" in arg_str:
                        for m in SKILL_PATH_RE.finditer(arg_str):
                            skills_used[m.group(1)] += 1
                elif ptype in ("custom_tool_call_output", "function_call_output"):
                    out_txt = extract_text_blocks(pl_dict.get("output"))
                    if CMD_EXIT_RE.search(out_txt) or out_txt.lstrip().startswith(
                        "Script failed"
                    ):
                        lines = [
                            ln.strip()
                            for ln in out_txt.splitlines()
                            if ln.strip()
                            and not ln.strip().startswith(
                                (
                                    "Chunk ID:",
                                    "Wall time",
                                    "Process exited",
                                    "Output:",
                                    "Script failed",
                                )
                            )
                        ]
                        ne = normalize_error(lines[0] if lines else out_txt)
                        if ne:
                            errs.append(ne)

    return {
        "store": "codex-nm" if is_nm else "codex",
        "sid": sid,
        "kind": "continuation" if seen_before_cutoff else "new",
        "is_subagent": is_sub,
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
    try:
        if harness in ("pi", "claude"):
            return scan_jsonl_session(harness, sid, path, cutoff_ts)
        if harness == "codex":
            return scan_codex_session(sid, path, cutoff_ts)
        return scan_gemini_file(store, sid, path, cutoff_ts)
    except OSError:
        return {"new_steps": 0}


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

    meta = load_gemini_db_meta(
        Path.home() / ".gemini",
        Path.home() / ".t3" / "userdata" / "providers" / "antigravity",
    )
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
        is_sub = bool(parent) or bool(r.get("is_subagent"))
        bucket = f"{store}:{'subagent' if is_sub else 'root'}:{r['kind']}"
        counts[bucket] += 1
        steps_sum[bucket] += r["new_steps"]

        proj = r["project"]
        if ws and proj in ("unknown", "Desktop", "Documents", "Programming"):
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
            for line in gotcha_records[proj]:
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
