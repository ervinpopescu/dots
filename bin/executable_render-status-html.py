#!/usr/bin/env python3
"""Render a compact, mobile-first, T3-theme-native HTML fleet status dashboard.

Usage:
  render-status-html.py [--config path] [--monitor-json path|-] [--note "text"]
"""

from __future__ import annotations

import argparse
import html
import json
import os
import pathlib
import re
import sys
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

PR_URL_RE = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+/([A-Za-z0-9_.-]+)/pull/(\d+))")
PR_NUM_RE = re.compile(r"\bPR #(\d+)\b")
SAFE_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
SAFE_OWNER_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
SAFE_URL_RE = re.compile(r"^(?:https?|file)://")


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
    queue_raw = os.environ.get("CPTN_FLEET_QUEUE_PATH") or data.get("queuePath") or ""
    out_raw = os.environ.get("CPTN_FLEET_HTML_PATH") or data.get("outputHtmlPath") or ""
    cache_raw = os.environ.get("CPTN_FLEET_CACHE_PATH") or data.get("cachePath") or ""
    tz_name = os.environ.get("CPTN_FLEET_TZ") or data.get("timezone") or "UTC"
    repo_owner = os.environ.get("CPTN_FLEET_REPO_OWNER") or data.get("repoOwner") or ""
    return {
        "queuePath": pathlib.Path(queue_raw).expanduser() if queue_raw else None,
        "outputHtmlPath": (
            pathlib.Path(out_raw).expanduser() if out_raw else state_dir / "fleet-status.html"
        ),
        "cachePath": (
            pathlib.Path(cache_raw).expanduser()
            if cache_raw
            else state_dir / "fleet-monitor-last.json"
        ),
        "timezone": tz_name,
        "repoOwner": repo_owner.strip(),
        "trackedItems": list(data.get("trackedItems") or []),
        "extraLinks": list(data.get("extraLinks") or []),
    }


def linkify(text: str, repo: str | None = None, repo_owner: str = "") -> str:
    escaped = html.escape(text, quote=True)
    linked_nums: set[str] = set()

    def repl_url(match: re.Match[str]) -> str:
        url = html.escape(match.group(0), quote=True)
        rname = html.escape(match.group(2), quote=True)
        num = match.group(3)
        linked_nums.add(num)
        return f'<a href="{url}" target="_blank" rel="noopener">{rname} #{num}</a>'

    out = PR_URL_RE.sub(repl_url, escaped)
    if repo and repo_owner and SAFE_REPO_RE.match(repo) and SAFE_OWNER_RE.match(repo_owner):

        def repl_num(match: re.Match[str]) -> str:
            num = match.group(1)
            if num in linked_nums:
                return match.group(0)
            url = html.escape(
                f"https://github.com/{repo_owner}/{repo}/pull/{num}",
                quote=True,
            )
            return f'<a href="{url}" target="_blank" rel="noopener">PR #{num}</a>'

        out = PR_NUM_RE.sub(repl_num, out)
    return out


def parse_queue_tables(md: str) -> tuple[list[dict], list[dict]]:
    bold_rows: list[dict] = []
    extra_rows: list[dict] = []
    section = ""
    for raw in md.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        if not line.startswith("|") or line.startswith(("| -", "| # ", "| Work ", "| Thread ")):
            continue
        parts = [c.strip() for c in line.strip("|").split("|")]
        if len(parts) == 5 and parts[0].isdigit():
            bold_rows.append(
                {
                    "num": int(parts[0]),
                    "project": parts[1],
                    "host": parts[2],
                    "state": parts[3],
                    "threadId": parts[4],
                }
            )
        elif len(parts) == 4 and section.startswith("Additional"):
            extra_rows.append(
                {
                    "work": parts[0],
                    "model": parts[1],
                    "state": parts[2],
                    "threadId": parts[3],
                }
            )
        elif len(parts) == 4 and section.startswith("Tracked"):
            extra_rows.append(
                {
                    "work": parts[0],
                    "model": f"{parts[1]} (tracked)",
                    "state": parts[2],
                    "threadId": parts[3],
                }
            )
    return bold_rows, extra_rows


def classify_badge(state: str) -> tuple[str, str]:
    s = state.lower()
    if "ready-for-captain" in s or "ready for captain merge" in s or "ready-to-merge" in s:
        return "ready", "READY TO MERGE"
    if s.startswith("running"):
        return "running", "RUNNING"
    if s.startswith(("stopping", "waiting")):
        return "waiting", "WAITING"
    if s.startswith("merged"):
        return "done", "MERGED"
    if s.startswith("done"):
        return "done", "DONE"
    if s.startswith("abandoned"):
        return "muted", "ABANDONED"
    if "codex" in s and "running" in s:
        return "review", "IN REVIEW"
    if s.startswith("pr-open"):
        return "pr", "PR OPEN"
    if s.startswith(("paused", "phase-1-done")):
        return "paused", "PAUSED"
    return "muted", state.split(":")[0][:16].upper()


def short_state(state: str, max_len: int = 165) -> str:
    s = re.sub(
        r"^(pr-open\s*\[[^\]]+\]:|pr-open:|running\s*\([^)]*\):|paused:|done\s*\([^)]*\):)\s*",
        "",
        state,
        flags=re.IGNORECASE,
    )
    if len(s) > max_len:
        return s[: max_len - 3].rstrip(" ,;.") + "..."
    return s


def pool_card(
    name: str,
    pct: int | None,
    sub: str,
    stop_pct: int,
    healthy: bool,
    reset_min: int | None = None,
    extra_cls: str = "",
    badge_text: str | None = None,
    cls_override: str | None = None,
) -> str:
    val = 0 if pct is None else max(0, min(100, pct))
    cls = cls_override or ("ok" if healthy else "bad")
    if cls_override is None and healthy and pct is not None and pct <= stop_pct + 6:
        cls = "warn"
    label = badge_text if badge_text is not None else ("OK" if healthy else "HELD")
    reset_txt = f" · {reset_min}m" if reset_min is not None else ""
    pct_txt = "?" if pct is None else f"{pct}%"
    return f"""
    <div class="card pool-card {html.escape(extra_cls, quote=True)}">
      <div class="card-top">
        <span class="pool-name">{html.escape(name)}</span>
        <span class="pill pill-{html.escape(cls, quote=True)}">{html.escape(label)}</span>
      </div>
      <div class="big-num">{html.escape(pct_txt)}</div>
      <div class="bar"><div class="fill fill-{html.escape(cls, quote=True)}" style="width:{val}%"></div></div>
      <div class="sub">{html.escape(sub)} · stop {stop_pct}%{html.escape(reset_txt)}</div>
    </div>"""


def _extract_hosts(monitor: dict) -> dict[str, dict]:
    hosts = monitor.get("hosts")
    if isinstance(hosts, dict):
        return {str(k): v for k, v in hosts.items() if isinstance(v, dict)}
    fallback: dict[str, dict] = {}
    for key, val in monitor.items():
        if isinstance(val, dict) and "threads" in val:
            fallback[str(key)] = val
    return fallback


def _google_card_details(gg: dict) -> tuple[str, str | None, str | None]:
    spent = float(gg.get("spent_usd") or 0.0)
    cache = gg.get("cache_pct")
    cache_txt = f"{cache}% hit" if cache is not None else "n/a hit"
    parts = [f"${spent:.2f} · {cache_txt}"]
    cooldowns = gg.get("model_cooldowns") or {}
    models = gg.get("models") or {}
    if cooldowns:
        notes = []
        for model, cd in sorted(cooldowns.items()):
            short_name = model.replace("gemini-", "")
            mins = cd.get("minutes_to_reset")
            if isinstance(mins, int):
                dur = f"{mins // 60}h" if mins >= 60 else f"{mins}m"
            else:
                dur = "held"
            notes.append(f"{short_name} {dur}")
        parts.append("held: " + ", ".join(notes))
    if gg.get("healthy") and cooldowns:
        return " · ".join(parts), "PARTIAL", "warn"
    if not gg.get("healthy") and models and all(not m.get("healthy") for m in models.values()):
        return " · ".join(parts), "HELD", "bad"
    return " · ".join(parts), None, None


def render_html(
    monitor: dict,
    *,
    note: str | None = None,
    queue_md: str = "",
    repo_owner: str = "",
    tz_name: str = "UTC",
    tracked_items: list[dict] | None = None,
    extra_links: list[dict] | None = None,
    now: datetime | None = None,
) -> str:
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        tz = ZoneInfo("UTC")
        tz_name = "UTC"
    now_dt = now.astimezone(tz) if now else datetime.now(tz)
    now_str = now_dt.strftime(f"%Y-%m-%d %H:%M {tz_name}")
    bold_rows, extra_rows = parse_queue_tables(queue_md)

    pools = monitor.get("pools") or {}
    cl = pools.get("claude") or {}
    cx = pools.get("codex") or {}
    ag = pools.get("agy_gemini") or {}
    ac = pools.get("agy_claude") or {}
    gg = pools.get("google") or {}

    g_sub, g_badge, g_cls = _google_card_details(gg)
    pool_cards = "".join(
        [
            pool_card(
                "Codex",
                cx.get("five_hour"),
                f"wk {cx.get('weekly', '?')}%",
                30,
                bool(cx.get("healthy")),
                cx.get("five_hour_min_to_reset"),
            ),
            pool_card(
                "Google Pi",
                gg.get("pct"),
                g_sub,
                20,
                bool(gg.get("healthy")),
                badge_text=g_badge,
                cls_override=g_cls,
            ),
            pool_card(
                "Claude",
                cl.get("five_hour"),
                f"wk {cl.get('weekly', '?')}%",
                30,
                bool(cl.get("healthy")),
                cl.get("five_hour_min_to_reset"),
            ),
            pool_card(
                "Agy Gem",
                ag.get("weekly"),
                f"5h {ag.get('five_hour', '?')}%",
                20,
                bool(ag.get("healthy")),
                ag.get("weekly_min_to_reset"),
            ),
            pool_card(
                "Agy Cl/G",
                ac.get("weekly"),
                f"5h {ac.get('five_hour', '?')}%",
                30,
                bool(ac.get("healthy")),
                ac.get("five_hour_min_to_reset"),
                extra_cls="pool-last",
            ),
        ]
    )

    hosts_data = _extract_hosts(monitor)
    active_items = []
    for host_key, hdata in hosts_data.items():
        for thread in hdata.get("threads") or []:
            if thread.get("status") in ("running", "starting", "preparing", "queued"):
                active_items.append((host_key.upper(), thread))

    if active_items:
        active_cards = "".join(
            f"""<div class="compact-row">
              <div class="row-left">
                <span class="host">{html.escape(host_label)}</span>
                <span class="item-title">{html.escape(str(t.get("title", "")))}</span>
              </div>
              <div class="row-right">
                <code>{html.escape(str(t.get("provider", "")))}</code>
                <span class="pill pill-running">{html.escape(str(t.get("status", "")).upper())}</span>
              </div>
            </div>"""
            for host_label, t in active_items
        )
    else:
        active_cards = (
            '<div class="muted" style="padding:4px 0">No active workers right now.</div>'
        )

    inbox = monitor.get("mirageInbox") or {}
    new_consults = inbox.get("newConsults") or []
    new_gchat = inbox.get("newGchatMessages") or []
    consult_upd = inbox.get("consultUpdates") or []
    new_cases = inbox.get("newCases") or []
    case_upd = inbox.get("caseUpdates") or []
    inbox_alerts = []
    for item in new_consults:
        inbox_alerts.append(
            f"<li><strong>NEW CONSULT:</strong> {html.escape(str(item.get('title', '')))}"
            f" - {html.escape(str(item.get('preview', '')))}</li>"
        )
    for item in consult_upd:
        inbox_alerts.append(
            f"<li><strong>CONSULT:</strong> {html.escape(str(item.get('title', '')))}"
            f" (+{int(item.get('newItems', 1))}) - {html.escape(str(item.get('preview', '')))}</li>"
        )
    for item in new_cases:
        inbox_alerts.append(
            f"<li><strong>NEW CASE:</strong> {html.escape(str(item.get('title', '')))}"
            f" - {html.escape(str(item.get('preview', '')))}</li>"
        )
    for item in case_upd:
        inbox_alerts.append(
            f"<li><strong>CASE:</strong> {html.escape(str(item.get('title', '')))}"
            f" (+{int(item.get('newItems', 1))}) - {html.escape(str(item.get('preview', '')))}</li>"
        )
    for item in new_gchat:
        inbox_alerts.append(
            f"<li><strong>GCHAT:</strong> {html.escape(str(item.get('title', '')))}"
            f" (+{int(item.get('newItems', 1))}) - {html.escape(str(item.get('preview', '')))}</li>"
        )
    tracked_count = int(inbox.get("trackedCount") or 0)
    if inbox_alerts:
        inbox_block = (
            '<div class="banner warn-box"><strong>Inbox Alerts:</strong>'
            f'<ul class="alert-list">{"".join(inbox_alerts)}</ul></div>'
        )
    else:
        inbox_block = (
            '<div class="inbox-line"><span>Inbox</span>'
            f'<span class="pill pill-ok">0 NEW ({tracked_count} tracked)</span></div>'
        )

    breaches = monitor.get("stopLimitBreaches") or []
    breach_banner = ""
    if breaches:
        items = ", ".join(f"{b.get('title', '')} ({b.get('pool', '')})" for b in breaches)
        breach_banner = f'<div class="banner bad">STOP LIMIT BREACH: {html.escape(items)}</div>'

    note_banner = (
        f'<div class="banner info"><strong>Latest:</strong> '
        f"{linkify(note, repo_owner=repo_owner)}</div>"
        if note
        else ""
    )

    ready_rows = []
    working_rows = []
    waiting_pr_rows = []
    other_rows = []
    for row in bold_rows:
        badge_cls = classify_badge(row["state"])[0]
        if badge_cls == "ready":
            ready_rows.append(row)
        elif badge_cls in ("running", "review", "waiting"):
            working_rows.append(row)
        elif badge_cls == "pr":
            waiting_pr_rows.append(row)
        else:
            other_rows.append(row)

    def make_pr_card(row: dict) -> str:
        b_cls, b_lbl = classify_badge(row["state"])
        return f"""<div class="item-card">
          <div class="item-head">
            <div class="item-title-wrap">
              <span class="item-title">{html.escape(row["project"])}</span>
              <span class="host">{html.escape(row["host"].upper())}</span>
            </div>
            <span class="pill pill-{b_cls}">{html.escape(b_lbl)}</span>
          </div>
          <div class="item-desc">{linkify(short_state(row["state"]), repo=row["project"], repo_owner=repo_owner)}</div>
        </div>"""

    ready_html = (
        "".join(make_pr_card(r) for r in ready_rows)
        or '<div class="card muted">None ready yet.</div>'
    )
    waiting_html = (
        "".join(make_pr_card(r) for r in working_rows + waiting_pr_rows + other_rows)
        or '<div class="muted">No queued items.</div>'
    )

    extra_all = list(extra_rows) + list(tracked_items or [])
    extra_cards = "".join(
        f"""<div class="item-card">
          <div class="item-head">
            <span class="item-title">{html.escape(str(r.get("work", "")))}</span>
            <span class="pill pill-{classify_badge(str(r.get("state", "")))[0]}">{html.escape(classify_badge(str(r.get("state", "")))[1])}</span>
          </div>
          <div class="item-desc">{linkify(short_state(str(r.get("state", "")), 180), repo=r.get("repo"), repo_owner=repo_owner)}</div>
        </div>"""
        for r in extra_all
    )

    link_items = []
    for entry in extra_links or []:
        url = str(entry.get("url") or "").strip()
        label = str(entry.get("label") or url).strip()
        if url and SAFE_URL_RE.match(url):
            link_items.append(
                f'<a href="{html.escape(url, quote=True)}" target="_blank" rel="noopener">'
                f"{html.escape(label)}</a>"
            )
    if link_items:
        extra_cards += (
            '<div class="item-card"><div class="item-head">'
            '<span class="item-title">Links</span>'
            '<span class="pill pill-done">REF</span></div>'
            f'<div class="item-desc">{" · ".join(link_items)}</div></div>'
        )
    if not extra_cards:
        extra_cards = '<div class="muted">No additional tracked items.</div>'

    routing = monitor.get("routing") or {}
    route_hosts = list(routing.keys()) if isinstance(routing, dict) else []
    route_cards = []
    for host in route_hosts:
        hmap = routing.get(host) or {}
        lines = []
        for tc in ("review", "hard_code", "easy_code", "audit"):
            cands = hmap.get(tc) or []
            top = (
                " -> ".join(f"{c['pool']}:{c['model'].split('/')[-1]}" for c in cands[:2])
                if cands
                else "PAUSED"
            )
            lines.append(
                f'<div class="route-line"><code>{html.escape(tc)}</code>'
                f"<span>{html.escape(top)}</span></div>"
            )
        route_cards.append(
            f'<div class="item-card"><div class="card-top">'
            f'<span class="host">{html.escape(str(host).upper())}</span>'
            f'<span class="sub">Live priority</span></div>{"".join(lines)}</div>'
        )
    routing_html = "".join(route_cards) or '<div class="muted">No routing data.</div>'

    hosts_summary = " + ".join(h.upper() for h in hosts_data) if hosts_data else "No hosts"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Fleet Status - {html.escape(now_str)}</title>
<style>
  :root {{
    --c-card: var(--card, #161b26);
    --c-sec: var(--secondary, #1f2737);
    --c-border: var(--border, #2b364a);
    --c-fg: var(--foreground, #eef2f8);
    --c-muted: var(--muted-foreground, var(--muted, #94a3b8));
    --c-ok: var(--success, #22c55e);
    --c-warn: var(--warning, #f59e0b);
    --c-bad: var(--destructive, #ef4444);
    --c-info: var(--info, #38bdf8);
    --c-pr: var(--chart-1, #818cf8);
    --c-code: var(--code-background, var(--secondary, #1f2737));
    --c-radius: var(--radius, 10px);
  }}
  * {{ box-sizing: border-box; }}
  html, body {{ margin: 0; padding: 0; width: 100%; overflow-x: hidden; color: var(--c-fg); font-family: var(--font-sans, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif); font-size: 13.5px; line-height: 1.4; -webkit-text-size-adjust: 100%; }}
  .wrap {{ width: 100%; margin: 0; padding: 0; }}
  .meta-bar {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; font-size: 12px; color: var(--c-muted); }}
  h2 {{ margin: 14px 0 7px; font-size: 11px; font-weight: 700; color: var(--c-muted); text-transform: uppercase; letter-spacing: 0.06em; }}
  .kpi-row {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; margin-bottom: 10px; }}
  .kpi {{ background: var(--c-card); border: 1px solid var(--c-border); border-radius: var(--c-radius); padding: 10px 8px; text-align: center; min-width: 0; }}
  .kpi .v {{ font-size: 20px; font-weight: 750; line-height: 1.1; }}
  .kpi .l {{ font-size: 11px; color: var(--c-muted); margin-top: 3px; }}
  .pool-grid {{ display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 8px; }}
  .card, .item-card {{ background: var(--c-card); border: 1px solid var(--c-border); border-radius: var(--c-radius); padding: 12px; min-width: 0; }}
  .pool-card {{ padding: 10px 11px; }}
  .card-top, .item-head {{ display: flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap; }}
  .item-title-wrap {{ display: flex; align-items: center; gap: 6px; flex-wrap: wrap; min-width: 0; }}
  .item-title {{ font-weight: 650; font-size: 13.5px; overflow-wrap: anywhere; }}
  .item-desc {{ margin-top: 5px; color: var(--c-fg); opacity: 0.86; font-size: 12.5px; overflow-wrap: anywhere; word-break: break-word; }}
  .pool-name {{ font-weight: 650; font-size: 11.5px; white-space: nowrap; }}
  .big-num {{ font-size: 20px; font-weight: 750; margin: 3px 0 5px; }}
  .bar {{ height: 5px; background: var(--c-sec); border-radius: 99px; overflow: hidden; margin-bottom: 5px; }}
  .fill {{ height: 100%; border-radius: 99px; }}
  .fill-ok {{ background: var(--c-ok); }} .fill-warn {{ background: var(--c-warn); }} .fill-bad {{ background: var(--c-bad); }}
  .sub, .muted {{ color: var(--c-muted); font-size: 11.5px; overflow-wrap: anywhere; }}
  .pill {{ display: inline-block; padding: 2px 7px; border-radius: 99px; font-size: 10px; font-weight: 700; letter-spacing: 0.03em; white-space: nowrap; flex-shrink: 0; }}
  .pill-ok, .pill-ready, .pill-done {{ background: color-mix(in srgb, var(--c-ok) 18%, transparent); color: var(--c-ok); }}
  .pill-running {{ background: color-mix(in srgb, var(--c-info) 18%, transparent); color: var(--c-info); }}
  .pill-review, .pill-pr {{ background: color-mix(in srgb, var(--c-pr) 20%, transparent); color: var(--c-pr); }}
  .pill-warn, .pill-waiting, .pill-paused {{ background: color-mix(in srgb, var(--c-warn) 18%, transparent); color: var(--c-warn); }}
  .pill-bad {{ background: color-mix(in srgb, var(--c-bad) 18%, transparent); color: var(--c-bad); }}
  .pill-muted {{ background: var(--c-sec); color: var(--c-muted); }}
  .host {{ font-size: 10px; font-weight: 700; padding: 1px 6px; border-radius: 5px; background: var(--c-sec); color: var(--c-fg); border: 1px solid var(--c-border); flex-shrink: 0; }}
  .banner {{ padding: 10px 12px; border-radius: var(--c-radius); margin-bottom: 10px; font-size: 12.5px; overflow-wrap: anywhere; }}
  .banner.info {{ background: color-mix(in srgb, var(--c-info) 11%, var(--c-card)); border: 1px solid color-mix(in srgb, var(--c-info) 36%, transparent); }}
  .banner.bad {{ background: color-mix(in srgb, var(--c-bad) 14%, var(--c-card)); border: 1px solid color-mix(in srgb, var(--c-bad) 42%, transparent); color: var(--c-bad); font-weight: 600; }}
  .banner.warn-box {{ background: color-mix(in srgb, var(--c-warn) 14%, var(--c-card)); border: 1px solid color-mix(in srgb, var(--c-warn) 42%, transparent); }}
  .inbox-line {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; background: var(--c-card); border: 1px solid var(--c-border); border-radius: var(--c-radius); padding: 9px 12px; margin-top: 10px; font-size: 12.5px; font-weight: 600; }}
  .compact-list {{ background: var(--c-card); border: 1px solid var(--c-border); border-radius: var(--c-radius); padding: 4px 12px; }}
  .compact-row {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; padding: 8px 0; border-bottom: 1px solid var(--c-border); }}
  .compact-row:last-child {{ border-bottom: none; }}
  .row-left, .row-right {{ display: flex; align-items: center; gap: 6px; min-width: 0; }}
  .grid-2 {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }}
  details {{ margin-top: 10px; background: var(--c-card); border: 1px solid var(--c-border); border-radius: var(--c-radius); padding: 0; }}
  summary {{ list-style: none; cursor: pointer; padding: 10px 12px; font-size: 12.5px; font-weight: 650; display: flex; justify-content: space-between; align-items: center; user-select: none; }}
  summary::-webkit-details-marker {{ display: none; }}
  summary::after {{ content: "+"; font-size: 15px; color: var(--c-muted); font-weight: 600; }}
  details[open] summary::after {{ content: "-"; }}
  .details-body {{ padding: 0 12px 12px; display: grid; grid-template-columns: 1fr; gap: 8px; }}
  .route-line {{ display: flex; justify-content: space-between; align-items: baseline; gap: 8px; padding: 5px 0; border-top: 1px solid var(--c-border); font-size: 12px; }}
  .route-line span {{ text-align: right; color: var(--c-fg); opacity: 0.9; overflow-wrap: anywhere; }}
  a {{ color: var(--c-info); text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
  code {{ font-family: var(--font-mono, ui-monospace, SFMono-Regular, Menlo, monospace); background: var(--c-code); padding: 1px 5px; border-radius: 4px; font-size: 11px; overflow-wrap: anywhere; }}
  .alert-list {{ margin: 6px 0 0; padding-left: 16px; }}
  @media (min-width: 640px) {{
    .details-body.two {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
  }}
  @media (max-width: 639px) {{
    .kpi-row {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    .pool-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    .pool-last {{ grid-column: 1 / -1; }}
    .grid-2 {{ grid-template-columns: 1fr; }}
  }}
</style>
</head>
<body>
<div class="wrap">
  <div class="meta-bar">
    <span>Updated {html.escape(now_str)}</span>
    <span>5-Pool Router · {html.escape(hosts_summary)}</span>
  </div>

  {breach_banner}
  {note_banner}

  <div class="kpi-row">
    <div class="kpi"><div class="v" style="color:var(--c-ok)">{len(ready_rows)}</div><div class="l">Ready to Merge</div></div>
    <div class="kpi"><div class="v" style="color:var(--c-info)">{len(active_items)}</div><div class="l">Active Now</div></div>
    <div class="kpi"><div class="v" style="color:var(--c-pr)">{len(waiting_pr_rows)}</div><div class="l">PRs in Queue</div></div>
    <div class="kpi"><div class="v">{tracked_count}</div><div class="l">Inbox Tracked</div></div>
  </div>

  <h2>Quota Pools</h2>
  <div class="pool-grid">{pool_cards}</div>

  {inbox_block}

  <h2>Ready for Merge ({len(ready_rows)})</h2>
  <div class="grid-2">{ready_html}</div>

  <h2>Active Workers ({len(active_items)})</h2>
  <div class="compact-list">{active_cards}</div>

  <details>
    <summary>All Goals &amp; Open PRs ({len(working_rows) + len(waiting_pr_rows) + len(other_rows)})</summary>
    <div class="details-body two">{waiting_html}</div>
  </details>

  <details>
    <summary>Additional Threads &amp; Links ({len(extra_all) + (1 if link_items else 0)})</summary>
    <div class="details-body two">{extra_cards}</div>
  </details>

  <details>
    <summary>Live Dynamic Routing Priority</summary>
    <div class="details-body two">{routing_html}</div>
  </details>
</div>
</body>
</html>
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default=None, help="Path to cptn-fleet config JSON")
    ap.add_argument(
        "--monitor-json",
        default=None,
        help="Path to fleet-monitor JSON or '-' for stdin",
    )
    ap.add_argument("--note", default=None, help="Latest event summary banner")
    ap.add_argument("--queue", default=None, help="Override queue markdown path")
    ap.add_argument("--output", default=None, help="Override output HTML path")
    ap.add_argument("--cache", default=None, help="Override monitor cache JSON path")
    ap.add_argument("--repo-owner", default=None, help="GitHub owner for PR #N links")
    ap.add_argument("--tz", default=None, help="IANA timezone name for timestamp")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    queue_path = pathlib.Path(args.queue).expanduser() if args.queue else cfg["queuePath"]
    out_path = pathlib.Path(args.output).expanduser() if args.output else cfg["outputHtmlPath"]
    cache_path = pathlib.Path(args.cache).expanduser() if args.cache else cfg["cachePath"]
    repo_owner = args.repo_owner if args.repo_owner is not None else cfg["repoOwner"]
    tz_name = args.tz if args.tz is not None else cfg["timezone"]

    monitor: dict = {}
    if args.monitor_json == "-":
        raw = sys.stdin.read()
        if raw.strip():
            try:
                monitor = json.loads(raw)
            except ValueError as exc:
                print(f"error: invalid monitor JSON on stdin: {exc}", file=sys.stderr)
                return 1
            _atomic_write_text(cache_path, json.dumps(monitor, indent=2) + "\n")
    elif args.monitor_json:
        try:
            monitor = json.loads(pathlib.Path(args.monitor_json).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"error: failed to read monitor JSON: {exc}", file=sys.stderr)
            return 1
        _atomic_write_text(cache_path, json.dumps(monitor, indent=2) + "\n")
    elif cache_path.is_file():
        try:
            monitor = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"warning: ignoring unreadable cache {cache_path}: {exc}", file=sys.stderr)

    queue_md = ""
    if queue_path and queue_path.is_file():
        try:
            queue_md = queue_path.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"warning: ignoring unreadable queue {queue_path}: {exc}", file=sys.stderr)
    _atomic_write_text(
        out_path,
        render_html(
            monitor,
            note=args.note,
            queue_md=queue_md,
            repo_owner=repo_owner,
            tz_name=tz_name,
            tracked_items=cfg["trackedItems"],
            extra_links=cfg["extraLinks"],
        ),
    )
    print(str(out_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
