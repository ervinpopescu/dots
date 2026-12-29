#!/usr/bin/env python3
"""Cross-harness local session transcript scanner (Python 3 stdlib only).

Scans 100% of matching sessions (full corpus or incremental delta of new
sessions and post-cutoff continuations) across:
  - ~/.gemini/*/brain/*/.system_generated/logs/transcript.jsonl
  - ~/.gemini/tmp/*/chats/*.{json,jsonl} and ~/.gemini/tmp/*/logs.json
  - ~/.t3/userdata/providers/antigravity/*/antigravity-acp/brain/*/.system_generated/logs/transcript.jsonl
  - ~/.pi/agent/sessions/**/*.jsonl
  - ~/.claude/projects/**/*.jsonl
  - ~/.codex/sessions/**/*.jsonl{,.gz,.zst,.bz2,.xz}
  - ~/.codex/archived_sessions/**/*.jsonl{,.gz,.zst,.bz2,.xz}
"""

from __future__ import annotations

import argparse
import bz2
import gzip
import hashlib
import json
import lzma
import os
import re
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import zlib
from collections import Counter, defaultdict
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO

try:
    from compression import zstd as _stdlib_zstd
except ImportError:  # Python < 3.14
    _stdlib_zstd = None

DECOMPRESS_ERRORS: tuple[type[BaseException], ...] = (
    OSError,
    EOFError,
    lzma.LZMAError,
    zlib.error,
) + ((_stdlib_zstd.ZstdError,) if _stdlib_zstd is not None else ())

CODEX_ROLLOUT_SUFFIXES = (".jsonl", ".jsonl.gz", ".jsonl.zst", ".jsonl.bz2", ".jsonl.xz")
HEX_HASH_RE = re.compile(r"^[0-9a-f]{32,64}$", re.IGNORECASE)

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


def default_host_name() -> str:
    if hasattr(os, "uname"):
        node = os.uname().nodename.strip()
        if node:
            return node
    return socket.gethostname().strip() or "unknown"


def default_watermark_path() -> Path:
    xdg_state = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg_state).expanduser() if xdg_state else Path.home() / ".local" / "state"
    return base / "session-audit" / "watermark.json"


def _empty_counts() -> dict[str, int]:
    return {"discovered": 0, "read": 0, "skipped": 0, "failed": 0, "reconciled": 0}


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


def resolve_cutoff(
    full: bool, since: str, watermark_path: Path, host: str | None = None
) -> tuple[str, float]:
    """Return (cutoff_iso, cutoff_ts) for the scan."""
    if full:
        return "", 0.0
    if since == "auto":
        if watermark_path.is_file():
            try:
                data = json.loads(watermark_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    hosts = data.get("hosts")
                    if host and isinstance(hosts, dict) and hosts:
                        host_entry = hosts.get(host)
                        if isinstance(host_entry, dict):
                            parsed = parse_timestamp(
                                host_entry.get("last_audit_iso")
                                or host_entry.get("last_audit_ts")
                            )
                            if parsed is not None:
                                return parsed
                        # Untracked host in a per-host watermark starts with a full scan.
                        return "", 0.0
                    parsed = parse_timestamp(
                        data.get("last_audit_iso") or data.get("last_audit_ts")
                    )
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


def _match_project_parts(parts: list[str]) -> str:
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
    if parts and not parts[0].startswith("."):
        return parts[0]
    return "unknown"


def infer_project(text: str) -> str:
    for m in HOME_PATH_RE.finditer(text):
        proj = _match_project_parts(m.group(1).split("/"))
        if proj != "unknown":
            return proj
    cur_home = str(Path.home()).rstrip("/") + "/"
    if cur_home != HOME_PREFIX and cur_home in text:
        dyn_re = re.compile(re.escape(cur_home) + r"([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+){0,6})")
        for m in dyn_re.finditer(text):
            proj = _match_project_parts(m.group(1).split("/"))
            if proj != "unknown":
                return proj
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
                if isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif not skip_tool_results and isinstance(item.get("functionResponse"), dict):
                    resp = item["functionResponse"].get("response")
                    if isinstance(resp, dict):
                        for k in ("error", "output", "result"):
                            nested = extract_text_blocks(resp.get(k))
                            if nested:
                                parts.append(nested)
                    else:
                        nested = extract_text_blocks(resp)
                        if nested:
                            parts.append(nested)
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
        if isinstance(val.get("text"), str):
            return val["text"]
        if isinstance(val.get("message"), str):
            return val["message"]
        if not skip_tool_results and isinstance(val.get("functionResponse"), dict):
            return extract_text_blocks([val])
        return "" if skip_tool_results else str(val.get("content") or "")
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


def _strip_rollout_suffix(name: str) -> str:
    for suffix in sorted(CODEX_ROLLOUT_SUFFIXES, key=len, reverse=True):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return Path(name).stem


def _is_codex_rollout(name: str) -> bool:
    return name.endswith(CODEX_ROLLOUT_SUFFIXES)


@contextmanager
def _open_bytes_maybe_compressed(path: Path) -> Iterator[BinaryIO]:
    """Open plain or compressed (.gz, .bz2, .xz, .zst) binary streams."""
    name = path.name
    if name.endswith(".gz"):
        with gzip.open(path, "rb") as f:
            yield f
        return
    if name.endswith(".bz2"):
        with bz2.open(path, "rb") as f:
            yield f
        return
    if name.endswith(".xz"):
        with lzma.open(path, "rb") as f:
            yield f
        return
    if name.endswith(".zst"):
        if _stdlib_zstd is not None:
            with _stdlib_zstd.open(path, "rb") as f:
                yield f
            return
        zstd_bin = shutil.which("zstd")
        if not zstd_bin:
            raise OSError("zstd decompression unavailable (requires Python 3.14+ or zstd CLI)")
        proc = subprocess.Popen(
            [zstd_bin, "-dc", "--", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert proc.stdout is not None and proc.stderr is not None
        err_occurred = False
        try:
            yield proc.stdout
        except BaseException:
            err_occurred = True
            proc.terminate()
            raise
        finally:
            try:
                proc.stdout.close()
            except OSError:
                pass
            stderr_bytes = proc.stderr.read()
            proc.stderr.close()
            rc = proc.wait()
            if not err_occurred and rc != 0:
                detail = stderr_bytes.decode("utf-8", errors="replace").strip()
                raise OSError(f"zstd failed (exit {rc}): {detail or path.name}")
        return
    with path.open("rb") as f:
        yield f


@contextmanager
def _open_utf8_lines(path: Path) -> Iterator[Iterator[tuple[int, str, str]]]:
    """Yield an iterator of (lineno, line_text, decode_error) from plain or compressed streams."""
    with _open_bytes_maybe_compressed(path) as f:

        def _gen() -> Iterator[tuple[int, str, str]]:
            for lineno, raw_line in enumerate(f, start=1):
                try:
                    yield lineno, raw_line.decode("utf-8"), ""
                except UnicodeDecodeError as exc:
                    yield (
                        lineno,
                        raw_line.decode("utf-8", errors="replace"),
                        f"invalid UTF-8 ({exc})",
                    )

        yield _gen()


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


def _load_gemini_cli_project_map(gemini_root: Path) -> dict[str, str]:
    """Map ~/.gemini/tmp/<slug> -> project path from ~/.gemini/projects.json."""
    out: dict[str, str] = {}
    projects_file = gemini_root / "projects.json"
    if not projects_file.is_file():
        return out
    try:
        data = json.loads(projects_file.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return out
    mapping = data.get("projects") if isinstance(data, dict) else None
    if isinstance(mapping, dict):
        for raw_path, slug in mapping.items():
            if isinstance(raw_path, str) and isinstance(slug, str) and slug:
                out[slug] = raw_path
    return out


def _resolve_gemini_cli_project(proj_dir: Path, slug_map: dict[str, str]) -> str:
    root_marker = proj_dir / ".project_root"
    if root_marker.is_file():
        try:
            raw_root = root_marker.read_text(encoding="utf-8", errors="replace").strip()
            if raw_root:
                cand = infer_project(raw_root)
                return cand if cand != "unknown" else (Path(raw_root).name or "unknown")
        except OSError:
            pass
    mapped_path = slug_map.get(proj_dir.name)
    if mapped_path:
        cand = infer_project(mapped_path)
        return cand if cand != "unknown" else (Path(mapped_path).name or proj_dir.name)
    if not HEX_HASH_RE.match(proj_dir.name):
        return proj_dir.name
    return "unknown"


def _check_dir(
    path: Path,
    store: str,
    stats: dict[str, dict[str, int]],
    errors: list[dict[str, str]],
) -> bool:
    """Return True if path is an accessible directory; record failed on permission/OS errors."""
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        stats[store]["failed"] += 1
        errors.append({"store": store, "path": str(path), "error": str(exc)})
        return False
    return stat.S_ISDIR(st.st_mode)


def _check_file_stat(
    path: Path,
    store: str,
    stats: dict[str, dict[str, int]],
    errors: list[dict[str, str]],
) -> os.stat_result | None:
    """Return stat_result if path is a regular file; record failed on permission/OS errors."""
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        stats[store]["failed"] += 1
        errors.append({"store": store, "path": str(path), "error": str(exc)})
        return None
    return st if stat.S_ISREG(st.st_mode) else None


def _walk_jsonl(
    base: Path,
    harness: str,
    cutoff_ts: float,
    stats: dict[str, dict[str, int]],
    errors: list[dict[str, str]],
    deferred_out: list[tuple[str, str, str, str, float]] | None = None,
) -> list[tuple[str, str, str, str, float]]:
    jobs: list[tuple[str, str, str, str, float]] = []
    if not _check_dir(base, harness, stats, errors):
        return jobs

    def _on_walk_err(exc: OSError) -> None:
        stats[harness]["failed"] += 1
        errors.append({"store": harness, "path": str(exc.filename or base), "error": str(exc)})

    for root, _, files in os.walk(base, onerror=_on_walk_err):
        for fn in sorted(files):
            if harness == "codex":
                if not _is_codex_rollout(fn):
                    continue
            elif not fn.endswith(".jsonl"):
                continue
            fp = os.path.join(root, fn)
            is_nm = ".no-mistakes-worktrees" in fp or "no-mistakes" in fp
            store = f"{harness}-nm" if is_nm else harness
            stats[store]["discovered"] += 1
            try:
                st = os.stat(fp)
            except OSError as exc:
                stats[store]["failed"] += 1
                errors.append({"store": store, "path": fp, "error": str(exc)})
                continue
            p = Path(fp)
            if harness == "codex":
                sid = _strip_rollout_suffix(fn)
            elif harness == "pi" and p.name == "session.jsonl":
                sid = p.parent.parent.name if p.parent.name.startswith("run-") else p.parent.name
            else:
                sid = p.stem
            if cutoff_ts > 0 and st.st_mtime <= cutoff_ts:
                if deferred_out is not None:
                    deferred_out.append((harness, store, sid, fp, cutoff_ts))
                else:
                    stats[store]["skipped"] += 1
                continue
            jobs.append((harness, store, sid, fp, cutoff_ts))
    return jobs


def _peek_codex_session_id(path: Path) -> str:
    """Read leading lines of a Codex rollout to extract session_meta.payload.id."""
    try:
        with _open_utf8_lines(path) as utf8_lines:
            for lineno, line, _decode_err in utf8_lines:
                if lineno > 8:
                    break
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except ValueError:
                    continue
                if isinstance(obj, dict) and obj.get("type") == "session_meta":
                    pl = obj.get("payload")
                    if isinstance(pl, dict):
                        meta_id = pl.get("id")
                        if isinstance(meta_id, str) and meta_id.strip():
                            return meta_id.strip()
                    break
    except DECOMPRESS_ERRORS:
        return ""
    return ""


def _collect_gemini_brain_jobs(
    store_name: str,
    brain_dir: Path,
    cutoff_ts: float,
    stats: dict[str, dict[str, int]],
    errors: list[dict[str, str]],
) -> list[tuple[str, str, str, str, float]]:
    jobs: list[tuple[str, str, str, str, float]] = []
    if not _check_dir(brain_dir, store_name, stats, errors):
        return jobs
    try:
        with os.scandir(brain_dir) as it:
            entries = sorted(it, key=lambda e: e.name)
    except OSError as exc:
        stats[store_name]["failed"] += 1
        errors.append({"store": store_name, "path": str(brain_dir), "error": str(exc)})
        return jobs
    for entry in entries:
        try:
            if not entry.is_dir():
                continue
        except OSError as exc:
            stats[store_name]["failed"] += 1
            errors.append({"store": store_name, "path": entry.path, "error": str(exc)})
            continue
        tp = Path(entry.path) / ".system_generated" / "logs" / "transcript.jsonl"
        st = _check_file_stat(tp, store_name, stats, errors)
        if st is None:
            continue
        stats[store_name]["discovered"] += 1
        if cutoff_ts > 0 and st.st_mtime <= cutoff_ts:
            stats[store_name]["skipped"] += 1
            continue
        jobs.append(("gemini", store_name, entry.name, str(tp), cutoff_ts))
    return jobs


def _collect_gemini_cli_files(
    gemini_root: Path,
    cutoff_ts: float,
    stats: dict[str, dict[str, int]],
    errors: list[dict[str, str]],
) -> list[tuple[Path, str, bool, float, str]]:
    """Discover Gemini CLI chat snapshots (~/.gemini/tmp/*/chats/**/*.{json,jsonl}) and logs.json."""
    tmp_root = gemini_root / "tmp"
    if not _check_dir(tmp_root, "gemini-cli", stats, errors):
        return []
    slug_map = _load_gemini_cli_project_map(gemini_root)
    discovered: list[tuple[Path, str, bool, float, str]] = []
    try:
        proj_dirs = sorted(tmp_root.iterdir())
    except OSError as exc:
        stats["gemini-cli"]["failed"] += 1
        errors.append({"store": "gemini-cli", "path": str(tmp_root), "error": str(exc)})
        return []

    def _on_chats_walk_err(exc: OSError) -> None:
        stats["gemini-cli"]["failed"] += 1
        errors.append(
            {"store": "gemini-cli", "path": str(exc.filename or tmp_root), "error": str(exc)}
        )

    for proj_dir in proj_dirs:
        if not _check_dir(proj_dir, "gemini-cli", stats, errors):
            continue
        proj_hint = _resolve_gemini_cli_project(proj_dir, slug_map)
        proj_chats: list[tuple[Path, str, bool, float, str]] = []
        chats_dir = proj_dir / "chats"
        if _check_dir(chats_dir, "gemini-cli", stats, errors):
            for root, dirs, files in os.walk(chats_dir, onerror=_on_chats_walk_err):
                dirs.sort()
                for fn in sorted(files):
                    if not fn.endswith((".json", ".jsonl")):
                        continue
                    fp = Path(root) / fn
                    stats["gemini-cli"]["discovered"] += 1
                    try:
                        mtime = fp.stat().st_mtime
                    except OSError as exc:
                        stats["gemini-cli"]["failed"] += 1
                        errors.append({"store": "gemini-cli", "path": str(fp), "error": str(exc)})
                        continue
                    rel_parts = fp.relative_to(chats_dir).parts
                    parent_sid_hint = rel_parts[0] if len(rel_parts) > 1 else ""
                    proj_chats.append((fp, proj_hint, False, mtime, parent_sid_hint))

        logs_file = proj_dir / "logs.json"
        logs_st = _check_file_stat(logs_file, "gemini-cli", stats, errors)
        logs_active = False
        if logs_st is not None:
            stats["gemini-cli"]["discovered"] += 1
            if cutoff_ts > 0 and logs_st.st_mtime <= cutoff_ts:
                stats["gemini-cli"]["skipped"] += 1
            else:
                logs_active = True

        has_active_chat = any(cutoff_ts <= 0 or item[3] > cutoff_ts for item in proj_chats)
        if cutoff_ts > 0 and not logs_active and not has_active_chat:
            stats["gemini-cli"]["skipped"] += len(proj_chats)
            continue

        # Keep older sibling chat snapshots in active projects so resumed logs.json
        # deduplication and multi-file session reconciliation see all prior prompts.
        discovered.extend(proj_chats)
        if logs_active and logs_st is not None:
            discovered.append((logs_file, proj_hint, True, logs_st.st_mtime, ""))

    return discovered


def _gemini_msg_id(msg: dict) -> str:
    raw = msg.get("id") if msg.get("id") not in (None, "") else msg.get("messageId")
    return str(raw) if raw is not None and str(raw) != "" else ""


def _apply_gemini_patch(target: dict, patch: dict) -> None:
    """Apply a Gemini CLI $patch delta onto an existing message dict."""
    control_keys = {
        "$patch",
        "$delete",
        "deleted",
        "removed",
        "type",
        "op",
        "id",
        "messageId",
        "sessionId",
        "session_id",
        "patch",
        "fields",
        "value",
        "removeIds",
        "orderIds",
    }
    unwrapped = (
        patch["patch"]
        if isinstance(patch.get("patch"), dict)
        else (
            patch["fields"]
            if isinstance(patch.get("fields"), dict)
            else (patch["value"] if isinstance(patch.get("value"), dict) else patch)
        )
    )
    for key, val in unwrapped.items():
        if key in control_keys:
            continue
        if (
            key in ("toolCalls", "tool_calls")
            and isinstance(val, list)
            and isinstance(target.get(key), list)
            and any(isinstance(tc, dict) and tc.get("id") for tc in val)
        ):
            existing_list = [dict(tc) if isinstance(tc, dict) else tc for tc in target[key]]
            by_tc_id = {
                str(tc["id"]): idx
                for idx, tc in enumerate(existing_list)
                if isinstance(tc, dict) and tc.get("id")
            }
            for tc in val:
                if isinstance(tc, dict) and tc.get("id") and str(tc["id"]) in by_tc_id:
                    existing_list[by_tc_id[str(tc["id"])]].update(tc)
                else:
                    existing_list.append(tc)
            target[key] = existing_list
        else:
            target[key] = val


def _apply_gemini_patch_record(
    obj: dict,
    sid_msgs: dict[str, list[dict]],
    rewound_by_sid: dict[str, set[str]],
    sid: str,
) -> None:
    """Replay single-message or batch Gemini CLI $patch updates and removals."""
    msgs_list = sid_msgs[sid]

    def _delete_id(target_id: object) -> None:
        if target_id is None or str(target_id) == "":
            return
        tid_str = str(target_id)
        rewound_by_sid[sid].add(tid_str)
        msgs_list[:] = [m for m in msgs_list if _gemini_msg_id(m) != tid_str]

    def _patch_one(target_id: object, patch_dict: object) -> None:
        if patch_dict is None:
            _delete_id(target_id)
            return
        if not isinstance(patch_dict, dict):
            return
        if (
            patch_dict.get("$delete") is True
            or patch_dict.get("deleted") is True
            or patch_dict.get("removed") is True
            or str(patch_dict.get("op") or "").lower() in ("remove", "delete")
        ):
            _delete_id(target_id or patch_dict.get("id") or patch_dict.get("messageId"))
            return
        target_msg: dict | None = None
        if target_id is not None and str(target_id) != "":
            tid_str = str(target_id)
            for m in reversed(msgs_list):
                if _gemini_msg_id(m) == tid_str:
                    target_msg = m
                    break
        elif msgs_list:
            target_msg = msgs_list[-1]
        if target_msg is not None:
            _apply_gemini_patch(target_msg, patch_dict)

    def _apply_batch_dict(batch: dict) -> bool:
        handled = False
        updates = batch.get("updates")
        if isinstance(updates, list):
            handled = True
            for entry in updates:
                if isinstance(entry, dict):
                    _patch_one(entry.get("id") or entry.get("messageId"), entry)
        elif isinstance(updates, dict):
            handled = True
            for tid, sub in updates.items():
                _patch_one(tid, sub)
        for rem_key in ("removeIds", "removals", "remove", "removed", "delete", "deleted"):
            rem_val = batch.get(rem_key)
            if isinstance(rem_val, list):
                handled = True
                for item in rem_val:
                    if isinstance(item, dict):
                        _delete_id(item.get("id") or item.get("messageId"))
                    else:
                        _delete_id(item)
        order_ids = batch.get("orderIds")
        if isinstance(order_ids, list):
            handled = True
            by_id: dict[str, list[dict]] = defaultdict(list)
            for m in msgs_list:
                mid = _gemini_msg_id(m)
                if mid:
                    by_id[mid].append(m)
            reordered: list[dict] = []
            seen_order: set[str] = set()
            for raw_oid in order_ids:
                if raw_oid is None or str(raw_oid) == "":
                    continue
                oid = str(raw_oid)
                if oid in seen_order:
                    continue
                seen_order.add(oid)
                if oid in by_id:
                    reordered.extend(by_id.pop(oid))
            for m in msgs_list:
                mid = _gemini_msg_id(m)
                if not mid or mid not in seen_order:
                    reordered.append(m)
            msgs_list[:] = reordered
        return handled

    patch_val = obj.get("$patch")
    if isinstance(patch_val, list):
        for entry in patch_val:
            if isinstance(entry, dict):
                _patch_one(entry.get("id") or entry.get("messageId"), entry)
            elif isinstance(entry, str):
                _delete_id(entry)
        return

    if isinstance(patch_val, dict):
        if _apply_batch_dict(patch_val):
            return
        explicit_id = (
            patch_val.get("id")
            or patch_val.get("messageId")
            or obj.get("id")
            or obj.get("messageId")
        )
        if explicit_id is not None and str(explicit_id) != "":
            _patch_one(explicit_id, patch_val)
            return
        if patch_val and all(v is None or isinstance(v, dict) for v in patch_val.values()):
            for tid, sub in patch_val.items():
                _patch_one(tid, sub)
            return
        _patch_one(None, patch_val)
        return

    if isinstance(patch_val, str):
        _patch_one(patch_val, obj)
        return

    if _apply_batch_dict(obj):
        return
    _patch_one(obj.get("id") or obj.get("messageId"), obj)


def _parse_gemini_cli_file(
    path: Path, is_logs_export: bool
) -> tuple[dict[str, dict], list[tuple[str, dict]], dict[str, set[str]], int, str]:
    """Return (meta_by_sid, records, rewound_by_sid, parse_errors, first_parse_error)."""
    meta_by_sid: dict[str, dict] = {}
    records: list[tuple[str, dict]] = []
    rewound_by_sid: dict[str, set[str]] = defaultdict(set)
    parse_errors = 0
    first_parse_error = ""

    if path.name.endswith(".jsonl"):
        default_sid = path.stem
        sid_msgs: dict[str, list[dict]] = defaultdict(list)
        with _open_utf8_lines(path) as utf8_lines:
            for lineno, raw_line, decode_err in utf8_lines:
                if decode_err:
                    parse_errors += 1
                    if not first_parse_error:
                        first_parse_error = f"line {lineno}: {decode_err}"
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError as exc:
                    if not decode_err:
                        parse_errors += 1
                        if not first_parse_error:
                            first_parse_error = f"line {lineno}: {exc}"
                    continue
                if not isinstance(obj, dict):
                    parse_errors += 1
                    if not first_parse_error:
                        first_parse_error = f"line {lineno}: expected JSON object"
                    continue
                sid = str(obj.get("sessionId") or obj.get("session_id") or default_sid)
                if obj.get("sessionId") or obj.get("session_id"):
                    default_sid = sid

                # Replay JSONL control records ($set, $patch, $rewindTo) before merging snapshots.
                op_name = (
                    obj.get("type")
                    if obj.get("type") in ("$set", "$patch", "$rewindTo")
                    else obj.get("op")
                )
                if "$set" in obj or op_name == "$set":
                    set_val = obj.get("$set")
                    if isinstance(set_val, dict):
                        set_payload = set_val
                    elif isinstance(set_val, str) and "value" in obj:
                        set_payload = {set_val: obj["value"]}
                    else:
                        set_payload = {
                            k: v
                            for k, v in obj.items()
                            if k not in ("$set", "type", "op", "sessionId", "session_id")
                        }
                    if isinstance(set_payload.get("messages"), list):
                        new_msgs = [
                            dict(m) for m in set_payload["messages"] if isinstance(m, dict)
                        ]
                        new_ids = {_gemini_msg_id(m) for m in new_msgs} - {""}
                        for prev in sid_msgs[sid]:
                            prev_id = _gemini_msg_id(prev)
                            if prev_id and prev_id not in new_ids:
                                rewound_by_sid[sid].add(prev_id)
                        for kept_id in new_ids:
                            rewound_by_sid[sid].discard(kept_id)
                        sid_msgs[sid] = new_msgs
                    meta_updates = {k: v for k, v in set_payload.items() if k != "messages"}
                    if meta_updates:
                        meta_by_sid.setdefault(sid, {}).update(meta_updates)
                    continue

                if "$patch" in obj or op_name == "$patch":
                    _apply_gemini_patch_record(obj, sid_msgs, rewound_by_sid, sid)
                    continue

                if "$rewindTo" in obj or op_name == "$rewindTo":
                    raw_target = obj.get("$rewindTo")
                    if isinstance(raw_target, dict):
                        target = (
                            raw_target.get("messageId")
                            if raw_target.get("messageId") not in (None, "")
                            else (
                                raw_target.get("id")
                                if raw_target.get("id") not in (None, "")
                                else raw_target.get("index")
                            )
                        )
                    elif raw_target is not None:
                        target = raw_target
                    else:
                        target = (
                            obj.get("messageId")
                            if obj.get("messageId") not in (None, "")
                            else (
                                obj.get("id")
                                if obj.get("id") not in (None, "")
                                else obj.get("index")
                            )
                        )
                    msgs_list = sid_msgs[sid]
                    if isinstance(target, int) and not isinstance(target, bool):
                        cut_idx = max(0, min(target, len(msgs_list)))
                    elif target is not None and str(target) != "":
                        tid_str = str(target)
                        cut_idx = (
                            0  # Missing rewind target clears all messages (Gemini CLI semantics).
                        )
                        for idx, m in enumerate(msgs_list):
                            if _gemini_msg_id(m) == tid_str:
                                cut_idx = idx
                                break
                    else:
                        cut_idx = 0
                    for dropped in msgs_list[cut_idx:]:
                        mid = _gemini_msg_id(dropped)
                        if mid:
                            rewound_by_sid[sid].add(mid)
                    del msgs_list[cut_idx:]
                    continue

                is_header = obj.get("type") in ("session", "session_meta", "metadata") or (
                    "messages" in obj
                    or (
                        ("sessionId" in obj or "session_id" in obj)
                        and "content" not in obj
                        and "message" not in obj
                        and "toolCalls" not in obj
                        and "tool_calls" not in obj
                    )
                )
                if is_header:
                    meta_by_sid.setdefault(sid, {}).update(
                        {k: v for k, v in obj.items() if k != "messages"}
                    )
                    if isinstance(obj.get("messages"), list):
                        for msg in obj["messages"]:
                            if isinstance(msg, dict):
                                m_sid = str(msg.get("sessionId") or msg.get("session_id") or sid)
                                sid_msgs[m_sid].append(dict(msg))
                else:
                    msg_copy = dict(obj)
                    sid_msgs[sid].append(msg_copy)
                    mid = _gemini_msg_id(msg_copy)
                    if mid:
                        rewound_by_sid[sid].discard(mid)

        for m_sid, ml in sid_msgs.items():
            for msg in ml:
                records.append((m_sid, msg))
        return meta_by_sid, records, rewound_by_sid, parse_errors, first_parse_error

    data = json.loads(path.read_bytes().decode("utf-8"))
    if is_logs_export:
        if not isinstance(data, list):
            raise ValueError(f"expected JSON list in {path.name}")
        for item in data:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("sessionId") or item.get("session_id") or path.stem)
            records.append((sid, item))
        return meta_by_sid, records, rewound_by_sid, 0, ""

    if isinstance(data, dict):
        messages = data.get("messages")
        if not isinstance(messages, list):
            raise TypeError(f"missing 'messages' list in {path.name}")
        sid = str(data.get("sessionId") or data.get("session_id") or path.stem)
        meta_by_sid[sid] = {k: v for k, v in data.items() if k != "messages"}
        for msg in messages:
            if isinstance(msg, dict):
                m_sid = str(msg.get("sessionId") or msg.get("session_id") or sid)
                records.append((m_sid, msg))
        return meta_by_sid, records, rewound_by_sid, 0, ""

    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("sessionId") or item.get("session_id") or path.stem)
            records.append((sid, item))
        return meta_by_sid, records, rewound_by_sid, 0, ""

    raise ValueError(f"unexpected JSON root type in {path.name}")


def scan_gemini_cli_chats(
    files: list[tuple[Path, str, bool, float, str]],
    cutoff_ts: float,
    stats: dict[str, dict[str, int]],
    errors: list[dict[str, str]],
) -> list[dict]:
    """Parse Gemini CLI chat snapshots and logs.json, grouping by session ID and unique message IDs."""
    grouped_msgs: dict[str, list[tuple[dict, str, bool, float, int]]] = defaultdict(list)
    grouped_meta: dict[str, dict] = defaultdict(dict)
    grouped_proj: dict[str, str] = {}
    grouped_files: dict[str, set[str]] = defaultdict(set)
    grouped_rewound: dict[str, dict[str, float]] = defaultdict(dict)
    grouped_parent_hint: dict[str, str] = {}
    seq = 0

    # Process oldest files first so newer snapshots/streams win session metadata updates.
    for fp, proj_hint, is_logs_export, mtime, parent_sid_hint in sorted(
        files, key=lambda item: (item[3], str(item[0]))
    ):
        try:
            meta_by_sid, records, rewound_by_sid, parse_errors, parse_detail = (
                _parse_gemini_cli_file(fp, is_logs_export)
            )
        except (OSError, ValueError, TypeError) as exc:
            stats["gemini-cli"]["failed"] += 1
            errors.append({"store": "gemini-cli", "path": str(fp), "error": str(exc)})
            continue

        if parse_errors > 0:
            stats["gemini-cli"]["failed"] += 1
            errors.append(
                {
                    "store": "gemini-cli",
                    "path": str(fp),
                    "error": f"{parse_errors} malformed JSONL line(s) ({parse_detail})",
                }
            )
        else:
            stats["gemini-cli"]["read"] += 1

        fp_str = str(fp)
        for sid, meta in meta_by_sid.items():
            grouped_meta[sid].update(meta)
            grouped_files[sid].add(fp_str)
            if proj_hint != "unknown" and grouped_proj.get(sid, "unknown") == "unknown":
                grouped_proj[sid] = proj_hint
            if parent_sid_hint and sid not in grouped_parent_hint:
                grouped_parent_hint[sid] = parent_sid_hint
        for sid, dropped_ids in rewound_by_sid.items():
            for mid in dropped_ids:
                grouped_rewound[sid][mid] = max(grouped_rewound[sid].get(mid, 0.0), mtime)
        for sid, msg in records:
            seq += 1
            grouped_msgs[sid].append((msg, fp_str, is_logs_export, mtime, seq))
            grouped_files[sid].add(fp_str)
            if proj_hint != "unknown" and grouped_proj.get(sid, "unknown") == "unknown":
                grouped_proj[sid] = proj_hint
            if parent_sid_hint and sid not in grouped_parent_hint:
                grouped_parent_hint[sid] = parent_sid_hint

    # Pre-collect all non-logs user prompts per project so resumed logs.json entries
    # using a different sessionId do not duplicate prompts already captured in chats/.
    seen_chat_prompts_by_proj: set[tuple[str, str, str]] = set()
    for sid, items in grouped_msgs.items():
        proj_for_sid = grouped_proj.get(sid, "unknown")
        rewound_map = grouped_rewound.get(sid) or {}
        for msg, _fp_str, from_logs, mtime, _order_idx in items:
            if from_logs:
                continue
            raw_id = msg.get("id") if msg.get("id") not in (None, "") else msg.get("messageId")
            if (
                raw_id is not None
                and str(raw_id) in rewound_map
                and rewound_map[str(raw_id)] >= mtime
            ):
                continue
            if str(msg.get("type") or msg.get("role") or "").lower() != "user":
                continue
            raw_c = msg.get("content") if msg.get("content") is not None else msg.get("message")
            clean_c = _clean_user_prompt(extract_text_blocks(raw_c))
            parsed_c = parse_timestamp(msg.get("timestamp") or msg.get("created_at"))
            if clean_c:
                seen_chat_prompts_by_proj.add(
                    (proj_for_sid, parsed_c[0] if parsed_c is not None else "", clean_c)
                )

    results: list[dict] = []
    for sid in sorted(grouped_msgs):
        src_files = grouped_files[sid]
        if len(src_files) > 1:
            stats["gemini-cli"]["reconciled"] += len(src_files) - 1

        meta = grouped_meta.get(sid, {})
        proj = grouped_proj.get(sid, "unknown")
        title = str(meta.get("summary") or meta.get("title") or "")
        is_sub = (
            bool(grouped_parent_hint.get(sid))
            or str(meta.get("kind") or "").lower() == "subagent"
            or bool(meta.get("isSubagent"))
            or bool(meta.get("parentSessionId"))
        )
        rewound_map = grouped_rewound.get(sid) or {}

        # Deduplicate messages by unique message ID (keeping richest/newest version).
        deduped: dict[
            tuple[str, ...], tuple[tuple[int, int, int, float, int], dict, bool, int]
        ] = {}
        for msg, _fp_str, from_logs, mtime, order_idx in grouped_msgs[sid]:
            raw_id = msg.get("id")
            if raw_id is None or str(raw_id) == "":
                raw_id = msg.get("messageId")
            if (
                raw_id is not None
                and str(raw_id) in rewound_map
                and rewound_map[str(raw_id)] >= mtime
            ):
                continue
            content_raw = (
                msg.get("content") if msg.get("content") is not None else msg.get("message")
            )
            content_txt = extract_text_blocks(content_raw)
            tool_calls = msg.get("toolCalls") or msg.get("tool_calls") or []
            tc_count = len(tool_calls) if isinstance(tool_calls, list) else 0
            priority = 0 if from_logs else 1
            score = (priority, tc_count, len(content_txt), mtime, order_idx)

            if raw_id is not None and str(raw_id) != "":
                key: tuple[str, ...] = ("id", str(raw_id))
            else:
                key = (
                    "anon",
                    str(msg.get("timestamp") or msg.get("created_at") or ""),
                    str(msg.get("type") or msg.get("role") or "").lower(),
                    content_txt[:120],
                )

            existing = deduped.get(key)
            if existing is None or score > existing[0]:
                deduped[key] = (score, msg, from_logs, order_idx)

        def _msg_sort_key(
            item: tuple[tuple[int, int, int, float, int], dict, bool, int],
        ) -> tuple[float, int, int]:
            _, msg, from_logs, order_idx = item
            parsed = parse_timestamp(msg.get("timestamp") or msg.get("created_at"))
            ts_val = parsed[1] if parsed is not None else float("inf")
            # Process chats/ before logs.json on timestamp ties so logs duplicates are recognized.
            return (ts_val, 1 if from_logs else 0, order_idx)

        ordered = sorted(deduped.values(), key=_msg_sort_key)

        errs: list[str] = []
        cmd_fails: list[str] = []
        gotchas: list[str] = []
        user_msgs: list[tuple[str, str]] = []
        seen_chat_prompts: set[tuple[str, str]] = set()
        for _score, msg, from_logs, _order_idx in ordered:
            if from_logs:
                continue
            if str(msg.get("type") or msg.get("role") or "").lower() != "user":
                continue
            raw_c = msg.get("content") if msg.get("content") is not None else msg.get("message")
            clean_c = _clean_user_prompt(extract_text_blocks(raw_c))
            parsed_c = parse_timestamp(msg.get("timestamp") or msg.get("created_at"))
            if clean_c:
                seen_chat_prompts.add((parsed_c[0] if parsed_c is not None else "", clean_c))
        seen_user_msgs: set[tuple[str, str]] = set()
        skills_used: Counter[str] = Counter()
        first_ts = ""
        last_ts = ""
        total_steps = 0
        new_steps = 0
        seen_before_cutoff = False
        in_delta = cutoff_ts <= 0
        reconciled_logs_only = False

        for _score, msg, from_logs, _order_idx in ordered:
            mtype = str(msg.get("type") or msg.get("role") or "").lower()
            content_raw = (
                msg.get("content") if msg.get("content") is not None else msg.get("message")
            )
            txt = extract_text_blocks(content_raw)
            parsed_ts = parse_timestamp(msg.get("timestamp") or msg.get("created_at"))
            ts_iso = parsed_ts[0] if parsed_ts is not None else ""

            # Reconcile logs.json prompt duplicates (same sid or resumed under a different sid).
            if from_logs and mtype == "user":
                clean_probe = _clean_user_prompt(txt)
                if clean_probe and (
                    (ts_iso, clean_probe) in seen_chat_prompts
                    or (proj, ts_iso, clean_probe) in seen_chat_prompts_by_proj
                ):
                    reconciled_logs_only = True
                    continue

            total_steps += 1
            if parsed_ts is not None:
                ts_iso, ts_epoch = parsed_ts
                if not first_ts:
                    first_ts = ts_iso
                last_ts = ts_iso
                if cutoff_ts > 0 and ts_epoch <= cutoff_ts:
                    seen_before_cutoff = True
                    in_delta = False
                    if proj == "unknown" and txt:
                        cand = infer_project(txt)
                        if cand != "unknown":
                            proj = cand
                    continue
                in_delta = True
            elif not in_delta:
                continue

            new_steps += 1
            if proj == "unknown" and txt:
                cand = infer_project(txt)
                if cand != "unknown":
                    proj = cand

            if "SKILL.md" in txt:
                for m in SKILL_PATH_RE.finditer(txt):
                    skills_used[m.group(1)] += 1

            tool_calls = msg.get("toolCalls") or msg.get("tool_calls") or []
            if isinstance(tool_calls, list):
                for tc in tool_calls:
                    if not isinstance(tc, dict):
                        continue
                    args_str = str(tc.get("args") or tc.get("input") or "")
                    if "SKILL.md" in args_str:
                        for m in SKILL_PATH_RE.finditer(args_str):
                            skills_used[m.group(1)] += 1
                    if proj == "unknown" and args_str:
                        cand = infer_project(args_str)
                        if cand != "unknown":
                            proj = cand
                    tc_status = str(tc.get("status") or "").lower()
                    tc_err = tc.get("error")
                    tc_res = extract_text_blocks(tc.get("result")) or extract_text_blocks(
                        tc.get("resultDisplay")
                    )
                    if tc_status in ("error", "failed") or tc_err:
                        err_raw = extract_text_blocks(tc_err) if tc_err else tc_res
                        ne = normalize_error(err_raw or str(tc.get("name") or "tool error"))
                        if ne:
                            errs.append(ne)
                    m_exit = CMD_EXIT_RE.search(tc_res)
                    if m_exit:
                        lines = [ln.strip() for ln in tc_res.splitlines() if ln.strip()]
                        tail = lines[-1] if lines else f"exit {m_exit.group(1)}"
                        cmd_fails.append(f"exit={m_exit.group(1)} | {normalize_error(tail)}")

            if mtype == "error":
                ne = normalize_error(txt)
                if ne:
                    errs.append(ne)
            elif mtype == "user":
                clean = _clean_user_prompt(txt)
                if clean:
                    prompt_key = (ts_iso, clean)
                    if not from_logs:
                        seen_chat_prompts.add(prompt_key)
                    if prompt_key not in seen_user_msgs:
                        seen_user_msgs.add(prompt_key)
                        user_msgs.append(prompt_key)
            elif mtype in ("gemini", "model", "assistant"):
                _collect_gotchas(txt, ts_iso, gotchas, limit=12)

        if new_steps > 0:
            results.append(
                {
                    "store": "gemini-cli",
                    "sid": sid,
                    "kind": "continuation" if seen_before_cutoff else "new",
                    "is_subagent": is_sub,
                    "project": proj,
                    "title": title,
                    "first_ts": first_ts,
                    "last_ts": last_ts,
                    "total_steps": total_steps,
                    "new_steps": new_steps,
                    "errs": set(errs),
                    "cmd_fails": set(cmd_fails),
                    "gotchas": gotchas,
                    "user_msgs": user_msgs,
                    "skills_used": skills_used,
                    "export_priority": 2,
                }
            )
        elif reconciled_logs_only and len(src_files) == 1:
            stats["gemini-cli"]["reconciled"] += 1
    return results


def list_session_jobs(
    cutoff_ts: float,
    stats: dict[str, dict[str, int]] | None = None,
    errors: list[dict[str, str]] | None = None,
) -> list[tuple[str, str, str, str, float]]:
    """Return list of (harness, store, sid, path, cutoff_ts) for matching files."""
    if stats is None:
        stats = defaultdict(_empty_counts)
    if errors is None:
        errors = []
    home = Path.home()
    jobs: list[tuple[str, str, str, str, float]] = []

    gemini_root = home / ".gemini"
    if _check_dir(gemini_root, "gemini", stats, errors):
        try:
            store_dirs = sorted(gemini_root.iterdir())
        except OSError as exc:
            stats["gemini"]["failed"] += 1
            errors.append({"store": "gemini", "path": str(gemini_root), "error": str(exc)})
            store_dirs = []
        for store_dir in store_dirs:
            if _check_dir(store_dir, store_dir.name, stats, errors):
                jobs.extend(
                    _collect_gemini_brain_jobs(
                        store_dir.name, store_dir / "brain", cutoff_ts, stats, errors
                    )
                )

    t3_agy_root = home / ".t3" / "userdata" / "providers" / "antigravity"
    if _check_dir(t3_agy_root, "t3-antigravity", stats, errors):
        try:
            prov_dirs = sorted(t3_agy_root.iterdir())
        except OSError as exc:
            stats["t3-antigravity"]["failed"] += 1
            errors.append(
                {"store": "t3-antigravity", "path": str(t3_agy_root), "error": str(exc)}
            )
            prov_dirs = []
        for prov_dir in prov_dirs:
            if _check_dir(prov_dir, "t3-antigravity", stats, errors):
                jobs.extend(
                    _collect_gemini_brain_jobs(
                        "t3-antigravity",
                        prov_dir / "antigravity-acp" / "brain",
                        cutoff_ts,
                        stats,
                        errors,
                    )
                )

    jobs.extend(_walk_jsonl(home / ".pi" / "agent" / "sessions", "pi", cutoff_ts, stats, errors))
    jobs.extend(_walk_jsonl(home / ".claude" / "projects", "claude", cutoff_ts, stats, errors))

    deferred_codex: list[tuple[str, str, str, str, float]] = []
    codex_active = _walk_jsonl(
        home / ".codex" / "sessions",
        "codex",
        cutoff_ts,
        stats,
        errors,
        deferred_out=deferred_codex if cutoff_ts > 0 else None,
    )
    codex_active.extend(
        _walk_jsonl(
            home / ".codex" / "archived_sessions",
            "codex",
            cutoff_ts,
            stats,
            errors,
            deferred_out=deferred_codex if cutoff_ts > 0 else None,
        )
    )
    jobs.extend(codex_active)
    if deferred_codex:
        if not codex_active:
            for _h, store, _sid, _fp, _cut in deferred_codex:
                stats[store]["skipped"] += 1
        else:
            active_codex_keys: set[tuple[str, str]] = set()
            for _h, store, file_sid, fp, _cut in codex_active:
                active_codex_keys.add((store, file_sid))
                meta_id = _peek_codex_session_id(Path(fp))
                if meta_id:
                    active_codex_keys.add((store, meta_id))
            for cand in deferred_codex:
                _h, store, file_sid, fp, _cut = cand
                if (store, file_sid) in active_codex_keys:
                    jobs.append(cand)
                    continue
                meta_id = _peek_codex_session_id(Path(fp))
                if meta_id and (store, meta_id) in active_codex_keys:
                    jobs.append(cand)
                else:
                    stats[store]["skipped"] += 1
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
    parse_errors = 0
    first_parse_error = ""
    seen_before_cutoff = False
    in_delta = cutoff_ts <= 0
    is_automated = "no-mistakes" in store

    with _open_utf8_lines(Path(path)) as utf8_lines:
        for lineno, line, decode_err in utf8_lines:
            total_steps += 1
            if decode_err:
                parse_errors += 1
                if not first_parse_error:
                    first_parse_error = f"line {lineno}: {decode_err}"
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError as exc:
                if not decode_err:
                    parse_errors += 1
                    if not first_parse_error:
                        first_parse_error = f"line {lineno}: {exc}"
                continue
            if not isinstance(obj, dict):
                parse_errors += 1
                if not first_parse_error:
                    first_parse_error = f"line {lineno}: expected JSON object"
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
        "path": path,
        "kind": "continuation" if seen_before_cutoff else "new",
        "project": proj_hint or "unknown",
        "first_ts": first_ts,
        "last_ts": last_ts,
        "total_steps": total_steps,
        "new_steps": new_steps,
        "parse_errors": parse_errors,
        "parse_error_detail": first_parse_error,
        "errs": set(errs),
        "cmd_fails": set(cmd_fails),
        "gotchas": gotchas,
        "user_msgs": user_msgs,
        "skills_used": skills_used,
        "export_priority": 2,
    }


def scan_jsonl_session(harness: str, sid: str, path: str, cutoff_ts: float) -> dict:
    """Scan a Pi or Claude Code JSONL transcript."""
    p = Path(path)
    is_sub = (harness == "pi" and p.name == "session.jsonl") or (
        harness == "claude" and p.parent.name == "subagents"
    )
    mirrored_ids = claude_mirror_ids(p) if harness == "claude" else set()
    is_mirror = harness == "claude" and "remote-control" in p.parts and bool(mirrored_ids)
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
    parse_errors = 0
    first_parse_error = ""
    seen_before_cutoff = False
    in_delta = cutoff_ts <= 0

    with _open_utf8_lines(p) as utf8_lines:
        for lineno, line, decode_err in utf8_lines:
            total_steps += 1
            if decode_err:
                parse_errors += 1
                if not first_parse_error:
                    first_parse_error = f"line {lineno}: {decode_err}"
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError as exc:
                if not decode_err:
                    parse_errors += 1
                    if not first_parse_error:
                        first_parse_error = f"line {lineno}: {exc}"
                continue
            if not isinstance(obj, dict):
                parse_errors += 1
                if not first_parse_error:
                    first_parse_error = f"line {lineno}: expected JSON object"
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
        "path": path,
        "kind": "continuation" if seen_before_cutoff else "new",
        "is_subagent": is_sub,
        "project": proj,
        "first_ts": first_ts,
        "last_ts": last_ts,
        "total_steps": total_steps,
        "new_steps": new_steps,
        "parse_errors": parse_errors,
        "parse_error_detail": first_parse_error,
        "errs": set(errs),
        "cmd_fails": set(),
        "gotchas": gotchas,
        "user_msgs": user_msgs,
        "skills_used": skills_used,
        "export_priority": 1 if is_mirror else 2,
        "disjoint_delta": is_mirror,
        "reconciled_empty": is_mirror and new_steps == 0,
    }


def scan_codex_session(sid: str, path: str, cutoff_ts: float) -> dict:
    """Scan a Codex CLI rollout transcript (plain or compressed JSONL)."""
    p = Path(path)
    proj = "unknown"
    is_sub = False
    is_nm = ".no-mistakes-worktrees" in path or "no-mistakes" in path
    is_archived = "archived_sessions" in p.parts
    is_compressed = not p.name.endswith(".jsonl")
    canonical_sid = sid
    errs: list[str] = []
    gotchas: list[str] = []
    user_msgs: list[tuple[str, str]] = []
    skills_used: Counter[str] = Counter()
    first_ts = ""
    last_ts = ""
    total_steps = 0
    new_steps = 0
    total_event_ids: set[str] = set()
    new_event_ids: set[str] = set()
    parse_errors = 0
    first_parse_error = ""
    seen_before_cutoff = False
    in_delta = cutoff_ts <= 0

    with _open_utf8_lines(p) as utf8_lines:
        for lineno, line, decode_err in utf8_lines:
            if decode_err:
                parse_errors += 1
                if not first_parse_error:
                    first_parse_error = f"line {lineno}: {decode_err}"
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError as exc:
                if not decode_err:
                    parse_errors += 1
                    if not first_parse_error:
                        first_parse_error = f"line {lineno}: {exc}"
                continue
            if not isinstance(obj, dict):
                parse_errors += 1
                if not first_parse_error:
                    first_parse_error = f"line {lineno}: expected JSON object"
                continue

            total_steps += 1
            ev_fp = hashlib.blake2b(
                json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8"),
                digest_size=12,
            ).hexdigest()
            total_event_ids.add(ev_fp)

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
                    meta_id = pl_dict.get("id")
                    if isinstance(meta_id, str) and meta_id.strip():
                        canonical_sid = meta_id.strip()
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
            new_event_ids.add(ev_fp)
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

    priority = (0 if is_archived else 2) + (0 if is_compressed else 1)
    return {
        "store": "codex-nm" if is_nm else "codex",
        "sid": canonical_sid,
        "path": path,
        "kind": "continuation" if seen_before_cutoff else "new",
        "is_subagent": is_sub,
        "project": proj,
        "first_ts": first_ts,
        "last_ts": last_ts,
        "total_steps": total_steps,
        "new_steps": new_steps,
        "total_event_ids": total_event_ids,
        "new_event_ids": new_event_ids,
        "parse_errors": parse_errors,
        "parse_error_detail": first_parse_error,
        "errs": set(errs),
        "cmd_fails": set(),
        "gotchas": gotchas,
        "user_msgs": user_msgs,
        "skills_used": skills_used,
        "export_priority": priority,
    }


def worker(job: tuple[str, str, str, str, float]) -> dict:
    harness, store, sid, path, cutoff_ts = job
    try:
        if harness in ("pi", "claude"):
            return scan_jsonl_session(harness, sid, path, cutoff_ts)
        if harness == "codex":
            return scan_codex_session(sid, path, cutoff_ts)
        return scan_gemini_file(store, sid, path, cutoff_ts)
    except DECOMPRESS_ERRORS as exc:
        return {
            "store": store,
            "sid": sid,
            "path": path,
            "new_steps": 0,
            "failed": True,
            "error": str(exc),
        }


def reconcile_results(results: list[dict], stats: dict[str, dict[str, int]]) -> list[dict]:
    """Merge alternate exports sharing (store, sid, is_subagent) into one session."""
    grouped: dict[tuple[str, str, bool], list[dict]] = defaultdict(list)
    for r in results:
        grouped[(r["store"], r["sid"], bool(r.get("is_subagent")))].append(r)

    merged: list[dict] = []
    for key in sorted(grouped):
        items = grouped[key]
        if len(items) == 1:
            merged.append(items[0])
            continue

        items.sort(
            key=lambda x: (
                int(x.get("export_priority", 0)),
                int(x.get("new_steps", 0)),
                int(x.get("total_steps", 0)),
            ),
            reverse=True,
        )
        primary = items[0]
        store = primary["store"]
        stats[store]["reconciled"] += len(items) - 1

        errs: set[str] = set()
        cmd_fails: set[str] = set()
        user_msgs: list[tuple[str, str]] = []
        seen_msgs: set[tuple[str, str]] = set()
        gotchas: list[str] = []
        seen_gotchas: set[str] = set()
        skills_used: Counter[str] = Counter()
        first_ts_vals: list[str] = []
        last_ts_vals: list[str] = []
        total_steps = primary["total_steps"]
        new_steps = primary["new_steps"]
        proj = primary["project"]
        title = primary.get("title") or ""
        kind = primary["kind"]

        for idx, item in enumerate(items):
            if item["kind"] == "continuation":
                kind = "continuation"
            if proj == "unknown" and item["project"] != "unknown":
                proj = item["project"]
            if not title and item.get("title"):
                title = item["title"]
            if item["first_ts"]:
                first_ts_vals.append(item["first_ts"])
            if item["last_ts"]:
                last_ts_vals.append(item["last_ts"])
            errs.update(item["errs"])
            cmd_fails.update(item["cmd_fails"])
            for msg in item["user_msgs"]:
                if msg not in seen_msgs:
                    seen_msgs.add(msg)
                    user_msgs.append(msg)
            for g in item["gotchas"]:
                if g not in seen_gotchas:
                    seen_gotchas.add(g)
                    gotchas.append(g)
            for sk, cnt in item["skills_used"].items():
                if item.get("disjoint_delta") and idx > 0:
                    skills_used[sk] += cnt
                else:
                    skills_used[sk] = max(skills_used[sk], cnt)
            if idx > 0:
                if item.get("disjoint_delta"):
                    total_steps += item["total_steps"]
                    new_steps += item["new_steps"]
                else:
                    total_steps = max(total_steps, item["total_steps"])
                    new_steps = max(new_steps, item["new_steps"])

        if all("total_event_ids" in item and "new_event_ids" in item for item in items):
            total_steps = len(set().union(*(item["total_event_ids"] for item in items)))
            new_steps = len(set().union(*(item["new_event_ids"] for item in items)))

        merged.append(
            {
                "store": store,
                "sid": primary["sid"],
                "kind": kind,
                "is_subagent": bool(primary.get("is_subagent")),
                "project": proj,
                "title": title,
                "first_ts": min(first_ts_vals) if first_ts_vals else "",
                "last_ts": max(last_ts_vals) if last_ts_vals else "",
                "total_steps": total_steps,
                "new_steps": new_steps,
                "errs": errs,
                "cmd_fails": cmd_fails,
                "gotchas": gotchas,
                "user_msgs": user_msgs,
                "skills_used": skills_used,
            }
        )
    return merged


def _can_use_process_pool(max_workers: int) -> bool:
    if max_workers <= 1:
        return False
    mod_file = globals().get("__file__")
    if not mod_file or mod_file == "<stdin>":
        return False
    return Path(mod_file).is_file()


def _sum_store_stats(stats: dict[str, dict[str, int]]) -> dict[str, int]:
    total = _empty_counts()
    for bucket in stats.values():
        for k in total:
            total[k] += int(bucket.get(k, 0))
    return total


def _write_summary(
    path: Path,
    scope_label: str,
    host_reports: list[dict],
    counts: Counter[str],
    steps_sum: Counter[str],
    skills_total: Counter[str],
    err_counts: dict[str, Counter[str]],
    err_projs: dict[str, set[str]],
    cmd_counts: dict[str, Counter[str]],
    cmd_projs: dict[str, set[str]],
) -> None:
    with path.open("w", encoding="utf-8") as f:
        f.write("=== HOST STATS ===\n")
        all_failures: list[tuple[str, dict]] = []
        for hr in sorted(host_reports, key=lambda item: item["host"]):
            c = hr["counts"]
            f.write(
                f"  host={hr['host']} status={hr['status']} "
                f"discovered={c['discovered']} read={c['read']} "
                f"skipped={c['skipped']} failed={c['failed']} "
                f"reconciled={c['reconciled']}\n"
            )
            for store in sorted(hr.get("by_store") or {}):
                sc = hr["by_store"][store]
                f.write(
                    f"    {store}: discovered={sc['discovered']} read={sc['read']} "
                    f"skipped={sc['skipped']} failed={sc['failed']} "
                    f"reconciled={sc['reconciled']}\n"
                )
            for err in hr.get("errors") or []:
                all_failures.append((hr["host"], err))

        if all_failures:
            f.write("\n=== HOST FAILURES ===\n")
            for host_name, err in all_failures[:100]:
                f.write(
                    f"  [{host_name}:{err.get('store', 'host')}] "
                    f"{err.get('path', '')}: {err.get('error', '')}\n"
                )

        f.write(f"\n=== SESSION AUDIT COVERAGE ({scope_label}) ===\n")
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
            for c_err, cnt in cmd_counts[b].most_common(35):
                projs = ",".join(sorted(cmd_projs[c_err])[:5])
                f.write(f"  {cnt:4d} sessions | projs=[{projs}] | {c_err}\n")


def _parse_expected_hosts(raw_list: list[str] | None) -> list[str]:
    hosts: list[str] = []
    for item in raw_list or []:
        for part in item.split(","):
            name = part.strip()
            if name and name not in hosts:
                hosts.append(name)
    return hosts


def _save_watermark(
    watermark_file: Path,
    host_updates: dict[str, dict],
    sessions_scanned: int,
    new_steps: int,
) -> tuple[Path, str]:
    """Merge host watermark entries into watermark_file using the min floor across all hosts."""
    wm_path = watermark_file.expanduser().resolve()
    wm_path.parent.mkdir(parents=True, exist_ok=True)
    existing_hosts: dict[str, dict] = {}
    if wm_path.is_file():
        try:
            old = json.loads(wm_path.read_text(encoding="utf-8"))
            if isinstance(old, dict) and isinstance(old.get("hosts"), dict):
                existing_hosts = dict(old["hosts"])
        except (OSError, ValueError):
            pass
    existing_hosts.update(host_updates)
    host_ts_pairs = [
        (float(v["last_audit_ts"]), str(v["last_audit_iso"]))
        for v in existing_hosts.values()
        if isinstance(v, dict) and v.get("last_audit_ts") and v.get("last_audit_iso")
    ]
    floor_ts, floor_iso = min(host_ts_pairs, key=lambda pair: pair[0])
    wm_payload = {
        "last_audit_iso": floor_iso,
        "last_audit_ts": floor_ts,
        "sessions_scanned": sessions_scanned,
        "new_steps": new_steps,
        "hosts": {k: existing_hosts[k] for k in sorted(existing_hosts)},
    }
    wm_path.write_text(json.dumps(wm_payload, indent=2) + "\n", encoding="utf-8")
    return wm_path, floor_iso


def _failed_host_report(host: str, status: str, path: str, error: str) -> dict:
    return {
        "host": host,
        "status": status,
        "scan_start_iso": "",
        "scan_start_ts": 0.0,
        "scope": "unknown",
        "counts": {**_empty_counts(), "failed": 1},
        "by_store": {},
        "sessions_scanned": 0,
        "new_steps": 0,
        "errors": [{"store": "host", "path": path, "error": error}],
    }


def merge_host_outputs(
    host_dirs: list[Path],
    out_dir: Path,
    watermark_file: Path,
    save_watermark: bool,
    expected_hosts: list[str],
) -> int:
    """Merge per-host scan output directories and guard cross-machine watermark updates."""
    out_dir = out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    host_reports: list[dict] = []
    reports_by_host: dict[str, dict] = {}
    seen_hosts: set[str] = set()
    counts: Counter[str] = Counter()
    steps_sum: Counter[str] = Counter()
    skills_total: Counter[str] = Counter()
    err_counts: dict[str, Counter[str]] = defaultdict(Counter)
    err_projs: dict[str, set[str]] = defaultdict(set)
    cmd_counts: dict[str, Counter[str]] = defaultdict(Counter)
    cmd_projs: dict[str, set[str]] = defaultdict(set)
    inventory: list[dict] = []
    root_inputs_chunks: list[str] = []
    gotchas_chunks: list[str] = []
    scopes: set[str] = set()
    failed_hosts: list[str] = []
    has_duplicate_host = False

    def _record_duplicate_host(host_name: str, dup_path: Path) -> None:
        nonlocal has_duplicate_host
        has_duplicate_host = True
        failed_hosts.append(host_name)
        existing = reports_by_host[host_name]
        existing["status"] = "partial_failure"
        existing["counts"]["failed"] = int(existing["counts"].get("failed", 0)) + 1
        existing.setdefault("errors", []).append(
            {
                "store": "host",
                "path": str(dup_path),
                "error": f"duplicate host report for {host_name}",
            }
        )

    for hdir in host_dirs:
        resolved = hdir.expanduser().resolve()
        report_path = resolved / "host_report.json"
        fallback_host = resolved.name or str(hdir)
        if not report_path.is_file():
            if fallback_host in seen_hosts:
                _record_duplicate_host(fallback_host, resolved)
                continue
            failed_hosts.append(fallback_host)
            seen_hosts.add(fallback_host)
            hr_fail = _failed_host_report(
                fallback_host, "failed", str(report_path), "missing host_report.json"
            )
            host_reports.append(hr_fail)
            reports_by_host[fallback_host] = hr_fail
            continue

        try:
            hr = json.loads(report_path.read_text(encoding="utf-8"))
            if (
                not isinstance(hr, dict)
                or "host" not in hr
                or not isinstance(hr.get("counts"), dict)
            ):
                raise ValueError("invalid host_report.json schema")
        except (OSError, ValueError) as exc:
            if fallback_host in seen_hosts:
                _record_duplicate_host(fallback_host, resolved)
                continue
            failed_hosts.append(fallback_host)
            seen_hosts.add(fallback_host)
            hr_fail = _failed_host_report(fallback_host, "failed", str(report_path), str(exc))
            host_reports.append(hr_fail)
            reports_by_host[fallback_host] = hr_fail
            continue

        host_name = str(hr["host"])
        if host_name in seen_hosts:
            _record_duplicate_host(host_name, resolved)
            continue
        seen_hosts.add(host_name)
        host_reports.append(hr)
        reports_by_host[host_name] = hr
        if hr.get("scope"):
            scopes.add(str(hr["scope"]))
        if hr.get("status") != "ok" or int(hr["counts"].get("failed", 0)) > 0:
            failed_hosts.append(host_name)

        for b, cnt in (hr.get("bucket_counts") or {}).items():
            counts[b] += int(cnt)
        for b, stp in (hr.get("bucket_steps") or {}).items():
            steps_sum[b] += int(stp)
        for sk, cnt in (hr.get("skills_used") or {}).items():
            skills_total[sk] += int(cnt)
        for b, mapping in (hr.get("err_counts") or {}).items():
            for e, cnt in mapping.items():
                err_counts[b][e] += int(cnt)
        for e, projs in (hr.get("err_projs") or {}).items():
            err_projs[e].update(projs)
        for b, mapping in (hr.get("cmd_counts") or {}).items():
            for c_err, cnt in mapping.items():
                cmd_counts[b][c_err] += int(cnt)
        for c_err, projs in (hr.get("cmd_projs") or {}).items():
            cmd_projs[c_err].update(projs)

        def _mark_artifact_failed(artifact_path: Path, reason: str) -> None:
            failed_hosts.append(host_name)
            hr["status"] = "partial_failure"
            hr["counts"]["failed"] = int(hr["counts"].get("failed", 0)) + 1
            hr.setdefault("errors", []).append(
                {"store": "host", "path": str(artifact_path), "error": reason}
            )

        inv_path = resolved / "sessions_inventory.json"
        if not inv_path.is_file():
            _mark_artifact_failed(inv_path, "missing sessions_inventory.json")
        else:
            try:
                inv_data = json.loads(inv_path.read_text(encoding="utf-8"))
                if not isinstance(inv_data, list):
                    raise ValueError("expected JSON list in sessions_inventory.json")
                for item in inv_data:
                    if isinstance(item, dict):
                        item.setdefault("host", host_name)
                        inventory.append(item)
            except (OSError, ValueError) as exc:
                _mark_artifact_failed(inv_path, str(exc))

        ri_path = resolved / "root_user_inputs.txt"
        if not ri_path.is_file():
            _mark_artifact_failed(ri_path, "missing root_user_inputs.txt")
        else:
            try:
                txt = ri_path.read_text(encoding="utf-8", errors="replace").strip()
                if txt:
                    root_inputs_chunks.append(f"\n#### HOST: {host_name} ####\n{txt}\n")
            except OSError as exc:
                _mark_artifact_failed(ri_path, str(exc))

        gp_path = resolved / "gotchas_by_project.txt"
        if not gp_path.is_file():
            _mark_artifact_failed(gp_path, "missing gotchas_by_project.txt")
        else:
            try:
                txt = gp_path.read_text(encoding="utf-8", errors="replace").strip()
                if txt:
                    gotchas_chunks.append(f"\n#### HOST: {host_name} ####\n{txt}\n")
            except OSError as exc:
                _mark_artifact_failed(gp_path, str(exc))

    for expected in expected_hosts:
        if expected not in seen_hosts:
            failed_hosts.append(expected)
            host_reports.append(
                _failed_host_report(
                    expected,
                    "missing",
                    expected,
                    "expected host report missing from merge inputs",
                )
            )

    scope_label = ", ".join(sorted(scopes)) if scopes else "merged"
    _write_summary(
        out_dir / "summary.txt",
        scope_label,
        host_reports,
        counts,
        steps_sum,
        skills_total,
        err_counts,
        err_projs,
        cmd_counts,
        cmd_projs,
    )
    (out_dir / "root_user_inputs.txt").write_text("".join(root_inputs_chunks), encoding="utf-8")
    (out_dir / "gotchas_by_project.txt").write_text("".join(gotchas_chunks), encoding="utf-8")
    (out_dir / "sessions_inventory.json").write_text(
        json.dumps(inventory, indent=2) + "\n", encoding="utf-8"
    )

    merged_status = "ok" if not failed_hosts else "partial_failure"
    merged_totals = _empty_counts()
    for hr in host_reports:
        for k in merged_totals:
            merged_totals[k] += int(hr["counts"].get(k, 0))
    merged_report = {
        "status": merged_status,
        "scope": scope_label,
        "counts": merged_totals,
        "failed_hosts": sorted(set(failed_hosts)),
        "hosts": [
            {
                "host": hr["host"],
                "status": hr["status"],
                "scan_start_iso": hr.get("scan_start_iso", ""),
                "scan_start_ts": hr.get("scan_start_ts", 0.0),
                "counts": hr["counts"],
                "by_store": hr.get("by_store", {}),
                "sessions_scanned": hr.get("sessions_scanned", 0),
                "new_steps": hr.get("new_steps", 0),
                "errors": hr.get("errors", []),
            }
            for hr in sorted(host_reports, key=lambda item: item["host"])
        ],
    }
    (out_dir / "host_report.json").write_text(
        json.dumps(merged_report, indent=2) + "\n", encoding="utf-8"
    )

    if save_watermark:
        if failed_hosts or not host_reports:
            reason = ", ".join(sorted(set(failed_hosts))) or "no hosts provided"
            print(
                f"warning: refusing to update cross-machine watermark due to partial host failure ({reason})",
                file=sys.stderr,
                flush=True,
            )
            return 1
        ts_pairs = [
            (float(hr["scan_start_ts"]), str(hr["scan_start_iso"]))
            for hr in host_reports
            if hr.get("scan_start_ts") and hr.get("scan_start_iso")
        ]
        if len(ts_pairs) != len(host_reports):
            print(
                "warning: refusing to update cross-machine watermark (missing host timestamps)",
                file=sys.stderr,
                flush=True,
            )
            return 1
        host_updates = {
            hr["host"]: {
                "last_audit_iso": hr["scan_start_iso"],
                "last_audit_ts": hr["scan_start_ts"],
                "discovered": hr["counts"]["discovered"],
                "read": hr["counts"]["read"],
                "skipped": hr["counts"]["skipped"],
                "failed": hr["counts"]["failed"],
                "reconciled": hr["counts"]["reconciled"],
                "sessions_scanned": hr.get("sessions_scanned", 0),
                "new_steps": hr.get("new_steps", 0),
            }
            for hr in host_reports
        }
        wm_path, floor_iso = _save_watermark(
            watermark_file, host_updates, sum(counts.values()), sum(steps_sum.values())
        )
        print(f"Saved cross-machine watermark to {wm_path} ({floor_iso})", flush=True)

    if has_duplicate_host:
        print(
            "error: duplicate host report(s) rejected during --merge-hosts",
            file=sys.stderr,
            flush=True,
        )
        return 1

    return 0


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
        help="Directory to write summary.txt, host_report.json, root_user_inputs.txt, gotchas_by_project.txt, and sessions_inventory.json",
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
        help="Update the watermark file after a zero-failure completion",
    )
    parser.add_argument(
        "--host",
        default=default_host_name(),
        help="Host label recorded in reports and watermarks (default: uname -n)",
    )
    parser.add_argument(
        "--merge-hosts",
        nargs="+",
        type=Path,
        default=None,
        help="Merge per-host output directories into --out-dir instead of scanning locally",
    )
    parser.add_argument(
        "--expected-hosts",
        nargs="+",
        default=None,
        help="Expected host names for --merge-hosts (comma- or space-separated); any missing host blocks watermark updates",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=min(16, os.cpu_count() or 8),
        help="Number of worker processes (default: min(16, cpu_count))",
    )
    args = parser.parse_args(argv)

    if args.merge_hosts:
        return merge_host_outputs(
            host_dirs=args.merge_hosts,
            out_dir=args.out_dir,
            watermark_file=args.watermark_file,
            save_watermark=args.save_watermark,
            expected_hosts=_parse_expected_hosts(args.expected_hosts),
        )

    try:
        cutoff_iso, cutoff_ts = resolve_cutoff(
            args.full, args.since, args.watermark_file, host=args.host
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    scan_start = datetime.now(timezone.utc)
    scan_start_iso = scan_start.strftime("%Y-%m-%dT%H:%M:%SZ")
    scan_start_ts = scan_start.timestamp()

    out_dir = args.out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    gemini_root = Path.home() / ".gemini"
    t3_agy_root = Path.home() / ".t3" / "userdata" / "providers" / "antigravity"
    meta = load_gemini_db_meta(gemini_root, t3_agy_root)

    store_stats: dict[str, dict[str, int]] = defaultdict(_empty_counts)
    host_errors: list[dict[str, str]] = []
    jobs = list_session_jobs(cutoff_ts, store_stats, host_errors)
    gemini_cli_files = _collect_gemini_cli_files(gemini_root, cutoff_ts, store_stats, host_errors)

    scope_label = f"since {cutoff_iso}" if cutoff_ts > 0 else "full corpus"
    total_candidates = len(jobs) + len(gemini_cli_files)
    print(
        f"Scanning {total_candidates} candidate files on {args.host} ({scope_label})...",
        flush=True,
    )

    raw_results: list[dict] = []
    codex_zero_new: list[dict] = []
    if jobs:
        max_workers = max(1, min(args.workers, len(jobs)))
        if _can_use_process_pool(max_workers):
            with ProcessPoolExecutor(max_workers=max_workers) as pool:
                worker_iter = list(pool.map(worker, jobs, chunksize=16))
        else:
            worker_iter = [worker(job) for job in jobs]
        for r in worker_iter:
            if r.get("failed"):
                st = r.get("store") or "unknown"
                store_stats[st]["failed"] += 1
                host_errors.append(
                    {
                        "store": st,
                        "path": r.get("path", ""),
                        "error": r.get("error", "read error"),
                    }
                )
            else:
                st = r["store"]
                if r.get("parse_errors", 0) > 0:
                    store_stats[st]["failed"] += 1
                    host_errors.append(
                        {
                            "store": st,
                            "path": r.get("path", ""),
                            "error": (
                                f"{r['parse_errors']} malformed JSONL line(s) "
                                f"({r.get('parse_error_detail', '')})"
                            ),
                        }
                    )
                else:
                    store_stats[st]["read"] += 1
                if r.get("reconciled_empty"):
                    store_stats[st]["reconciled"] += 1
                if r["new_steps"] > 0:
                    raw_results.append(r)
                elif st in ("codex", "codex-nm") and r.get("total_steps", 0) > 0:
                    codex_zero_new.append(r)

    if codex_zero_new:
        active_codex_triples = {
            (r["store"], r["sid"], bool(r.get("is_subagent")))
            for r in raw_results
            if r.get("store") in ("codex", "codex-nm")
        }
        for zr in codex_zero_new:
            if (zr["store"], zr["sid"], bool(zr.get("is_subagent"))) in active_codex_triples:
                raw_results.append(zr)

    if gemini_cli_files:
        raw_results.extend(
            scan_gemini_cli_chats(gemini_cli_files, cutoff_ts, store_stats, host_errors)
        )

    results = reconcile_results(raw_results, store_stats)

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
        db_title, ws, parent = meta.get((store, sid), ("", "", ""))
        title = r.get("title") or db_title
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
                "host": args.host,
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

    host_totals = _sum_store_stats(store_stats)
    host_status = "ok" if host_totals["failed"] == 0 else "partial_failure"
    host_report = {
        "host": args.host,
        "status": host_status,
        "scan_start_iso": scan_start_iso,
        "scan_start_ts": scan_start_ts,
        "scope": scope_label,
        "counts": host_totals,
        "by_store": {k: dict(store_stats[k]) for k in sorted(store_stats)},
        "sessions_scanned": sum(counts.values()),
        "new_steps": sum(steps_sum.values()),
        "errors": host_errors,
        "bucket_counts": dict(counts),
        "bucket_steps": dict(steps_sum),
        "skills_used": dict(skills_total),
        "err_counts": {b: dict(cnts) for b, cnts in err_counts.items()},
        "err_projs": {e: sorted(projs) for e, projs in err_projs.items()},
        "cmd_counts": {b: dict(cnts) for b, cnts in cmd_counts.items()},
        "cmd_projs": {c: sorted(projs) for c, projs in cmd_projs.items()},
    }

    _write_summary(
        out_dir / "summary.txt",
        scope_label,
        [host_report],
        counts,
        steps_sum,
        skills_total,
        err_counts,
        err_projs,
        cmd_counts,
        cmd_projs,
    )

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

    with (out_dir / "host_report.json").open("w", encoding="utf-8") as f:
        json.dump(host_report, f, indent=2)
        f.write("\n")

    if args.save_watermark:
        if host_totals["failed"] > 0:
            print(
                f"warning: refusing to update watermark for {args.host} due to "
                f"{host_totals['failed']} failed file(s)",
                file=sys.stderr,
                flush=True,
            )
            return 1
        host_updates = {
            args.host: {
                "last_audit_iso": scan_start_iso,
                "last_audit_ts": scan_start_ts,
                "discovered": host_totals["discovered"],
                "read": host_totals["read"],
                "skipped": host_totals["skipped"],
                "failed": host_totals["failed"],
                "reconciled": host_totals["reconciled"],
                "sessions_scanned": sum(counts.values()),
                "new_steps": sum(steps_sum.values()),
            }
        }
        wm_path, floor_iso = _save_watermark(
            args.watermark_file, host_updates, sum(counts.values()), sum(steps_sum.values())
        )
        print(f"Saved watermark to {wm_path} ({floor_iso})", flush=True)

    print(
        f"Done ({args.host}): {sum(counts.values())} sessions, {sum(steps_sum.values())} steps "
        f"[discovered={host_totals['discovered']} read={host_totals['read']} "
        f"skipped={host_totals['skipped']} failed={host_totals['failed']} "
        f"reconciled={host_totals['reconciled']}] -> {out_dir}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
