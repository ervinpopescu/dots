#!/usr/bin/env python3
"""Summarize token use and estimated cost per session since a UTC timestamp.

Usage:
  thread-usage.py [SINCE] [--sessions-dir PATH] [--ssh TARGET ...] [--json]
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys

# Approximate USD per 1M tokens: (input, cache_write, cache_read, output).
MODEL_RATES: dict[str, tuple[float, float, float, float]] = {
    "claude-opus": (5.0, 6.25, 0.5, 25.0),
    "claude-sonnet": (3.0, 3.75, 0.3, 15.0),
    "claude-haiku": (0.8, 1.0, 0.08, 4.0),
}
DEFAULT_RATE: tuple[float, float, float, float] = (3.0, 3.75, 0.3, 15.0)

SCAN_SCRIPT_TEMPLATE = r"""
import json, pathlib
CFG = __CFG_JSON__
root = pathlib.Path(CFG["sessionsDir"]).expanduser()
since = CFG["since"]
rows = {}
if root.is_dir():
    for path in root.rglob("*.jsonl"):
        seen = {}
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for idx, line in enumerate(handle):
                    if '"usage"' not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    msg = obj.get("message")
                    if not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict):
                        continue
                    ts = str(obj.get("timestamp") or "")
                    if since and ts < since:
                        continue
                    mid = msg.get("id")
                    key = str(mid) if mid else f"{path.name}:{ts}:{idx}"
                    seen[key] = (msg["usage"], str(obj.get("cwd") or ""), str(msg.get("model") or ""))
        except OSError:
            continue
        for usage, cwd, model in seen.values():
            folder = cwd.split("/worktrees/")[-1][-60:] if cwd else path.parent.name[-60:]
            rec = rows.setdefault(folder, [0, 0, 0, 0, 0, model])
            rec[0] += 1
            for i, k in enumerate(
                ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"),
                1,
            ):
                val = usage.get(k)
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    rec[i] += int(val)
            if not rec[5] and model:
                rec[5] = model
print(json.dumps(rows))
"""


def _rate_for_model(model: str) -> tuple[float, float, float, float]:
    low = (model or "").lower()
    for prefix, rate in MODEL_RATES.items():
        if prefix in low:
            return rate
    return DEFAULT_RATE


def estimate_cost(
    input_tokens: int,
    cache_write: int,
    cache_read: int,
    output_tokens: int,
    model: str,
) -> float:
    r_in, r_cw, r_cr, r_out = _rate_for_model(model)
    return (
        input_tokens * r_in + cache_write * r_cw + cache_read * r_cr + output_tokens * r_out
    ) / 1_000_000.0


def scan_local_sessions(sessions_dir: pathlib.Path, since: str = "") -> dict[str, list]:
    script = SCAN_SCRIPT_TEMPLATE.replace(
        "__CFG_JSON__",
        repr({"sessionsDir": str(sessions_dir), "since": since}),
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(proc.stderr.strip() or f"scan failed with exit {proc.returncode}")
    return json.loads(proc.stdout)


def scan_remote_sessions(
    target: str,
    sessions_dir: str = "~/.claude/projects",
    since: str = "",
) -> dict[str, list]:
    script = SCAN_SCRIPT_TEMPLATE.replace(
        "__CFG_JSON__",
        repr({"sessionsDir": sessions_dir, "since": since}),
    )
    proc = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", target, "python3", "-"],
        input=script,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(proc.stderr.strip() or f"ssh scan failed for {target}")
    return json.loads(proc.stdout)


def merge_rows(target: dict[str, list], incoming: dict[str, list], prefix: str = "") -> None:
    for folder, vals in incoming.items():
        key = f"{prefix}:{folder}" if prefix else folder
        rec = target.setdefault(key, [0, 0, 0, 0, 0, vals[5] if len(vals) > 5 else ""])
        for i in range(5):
            rec[i] += int(vals[i])
        if not rec[5] and len(vals) > 5 and vals[5]:
            rec[5] = vals[5]


def summarize_rows(rows: dict[str, list]) -> list[dict]:
    items = []
    for folder, rec in rows.items():
        calls, inp, cw, cr, out = (int(rec[i]) for i in range(5))
        model = str(rec[5]) if len(rec) > 5 else ""
        est = estimate_cost(inp, cw, cr, out, model)
        items.append(
            {
                "folder": folder,
                "model": model,
                "calls": calls,
                "input_tokens": inp,
                "cache_write_tokens": cw,
                "cache_read_tokens": cr,
                "output_tokens": out,
                "est_usd": round(est, 4),
            }
        )
    items.sort(key=lambda r: (-r["est_usd"], -r["calls"], r["folder"]))
    return items


def format_table(items: list[dict]) -> str:
    lines = [
        f"{'calls':>5} {'input':>8} {'cache wr':>9} {'cache rd':>10} {'output':>8} {'est$':>7}  folder"
    ]
    for r in items:
        lines.append(
            f"{r['calls']:5} {r['input_tokens']:8} {r['cache_write_tokens']:9} "
            f"{r['cache_read_tokens']:10} {r['output_tokens']:8} {r['est_usd']:7.2f}  "
            f"{r['folder']} {r['model']}".rstrip()
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "since",
        nargs="?",
        default="",
        help="UTC ISO timestamp prefix lower bound (e.g. 2026-12-25T20:40)",
    )
    ap.add_argument(
        "--sessions-dir",
        default=os.environ.get("CPTN_CLAUDE_SESSIONS_DIR") or "~/.claude/projects",
        help="Local session JSONL root directory",
    )
    ap.add_argument(
        "--ssh",
        action="append",
        default=[],
        help="Additional remote SSH target (user@host) to include",
    )
    ap.add_argument(
        "--remote-sessions-dir",
        default="~/.claude/projects",
        help="Session JSONL root on remote SSH hosts",
    )
    ap.add_argument("--json", action="store_true", help="Print JSON summary")
    args = ap.parse_args(argv)

    merged: dict[str, list] = {}
    local_dir = pathlib.Path(args.sessions_dir).expanduser()
    merge_rows(merged, scan_local_sessions(local_dir, since=args.since))
    for target in args.ssh:
        try:
            remote = scan_remote_sessions(target, args.remote_sessions_dir, since=args.since)
            merge_rows(merged, remote, prefix=target.split("@")[-1])
        except RuntimeError as exc:
            print(f"warning: {exc}", file=sys.stderr)

    items = summarize_rows(merged)
    if args.json:
        print(json.dumps(items, indent=2))
    else:
        print(format_table(items))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
