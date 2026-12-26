#!/usr/bin/env python3
"""Render a plain, open, T3-theme-native HTML fleet status page.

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
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
SAFE_URL_RE = re.compile(r"^(?:https?|file)://")
PR_HEAD_RE = re.compile(
    r"^(?:draft\s+)?PR #(?P<num>\d+)"
    r"(?:\s+https://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)/pull/\d+)?"
    r"\s*(?:\((?P<facts>[^)]*)\))?[.,;:]?\s*"
)
INLINE_RE = re.compile(
    r"`(?P<code>[^`]+)`"
    r"|https://github\.com/(?P<uowner>[A-Za-z0-9_.-]+)/(?P<urepo>[A-Za-z0-9_.-]+)/pull/(?P<unum>\d+)"
    r"|(?P<rrepo>\b[A-Za-z][\w-]+) #(?P<rnum>\d+)\b"
)
STAGES = [
    ("fix", "Fixes to make", "The PR's own worker makes these."),
    ("recheck", "Fixed, review checks again", ""),
    ("review", "Waiting for the first review", ""),
    ("hold", "On hold", ""),
    ("later", "Paused or not started", ""),
    ("finished", "Finished", ""),
]
ALERT_GROUPS = (
    ("newConsults", "New consult"),
    ("consultUpdates", "Consult updated"),
    ("newCases", "New case"),
    ("caseUpdates", "Case updated"),
    ("newGchatMessages", "Chat message"),
)
CSS = """
:root{color-scheme:dark;--bg:var(--background,#1e1e2e);--fg:var(--foreground,#cdd6f4);--dim:var(--muted-foreground,#a6adc8);
--line:var(--border,#45475a);--link:var(--info,#89b4fa);--go:var(--success,#a6e3a1);--stop:var(--warning,#fab387);--code:var(--code-background,#313244)}
*{box-sizing:border-box}
html,body{background:var(--bg);overflow-x:hidden}
body{margin:0;color:var(--fg);font:15px/1.5 var(--font-sans,system-ui,-apple-system,"Segoe UI",sans-serif);-webkit-text-size-adjust:100%}
main{max-width:860px;margin:0 auto;padding:28px 20px 48px}
h1{font-size:25px;line-height:1.25;font-weight:600;letter-spacing:-.01em;margin:0;max-width:26em;text-wrap:balance}
h2{font-size:17px;line-height:1.3;font-weight:600;margin:0}
h2 span{color:var(--dim);font-weight:400;margin-left:4px}
section{margin-top:40px}
p{margin:0;max-width:66ch;overflow-wrap:anywhere}
header p{margin-top:10px}
.lead,.facts,small,footer{color:var(--dim)}
.lead{font-size:14px;margin-top:2px}
a{color:var(--link);text-underline-offset:3px;text-decoration-thickness:1px}
a:focus-visible{outline:2px solid var(--link);outline-offset:2px;border-radius:2px}
code{font:.87em var(--font-mono,ui-monospace,Menlo,monospace);background:var(--code);padding:1px 4px;border-radius:3px;overflow-wrap:anywhere}
.facts code{background:none;padding:0}
.work{list-style:none;margin:14px 0 0;padding:0}
.work li{display:grid;grid-template-columns:176px minmax(0,1fr);gap:0 24px;padding:9px 0}
.name{font-weight:600;overflow-wrap:anywhere}
.name a{text-decoration:none}.name a:hover{text-decoration:underline}
.facts{font-size:13px;margin-top:2px}
.alerts{margin:0 0 24px;padding:12px 16px 12px 32px;border-left:4px solid var(--stop);background:var(--code);overflow-wrap:anywhere}
table{border-collapse:collapse;width:100%;margin-top:14px}
th{text-align:left;font-weight:600}
th,td{padding:7px 0;vertical-align:top}
.quota th{width:176px;padding-right:24px}
.quota .g{padding:14px 24px 0 0}
.quota .n{width:184px;padding-right:20px;font-variant-numeric:tabular-nums}
.quota .s{width:256px}
small{display:block;font-size:13px;overflow-wrap:anywhere}
.gauge{position:relative;height:8px;background:var(--code);min-width:90px}
.gauge i{position:absolute;inset:0 auto 0 0;background:var(--go)}
.gauge.shut i{background:var(--stop)}
.gauge b{position:absolute;top:-5px;bottom:-5px;width:2px;background:var(--fg)}
.routes th{width:200px;font-weight:400;color:var(--dim)}
.routes td{overflow-wrap:anywhere}
footer{margin-top:48px;font-size:14px}
@media(max-width:640px){
main{padding:20px 16px 36px}h1{font-size:22px}section{margin-top:32px}
.work li{grid-template-columns:1fr;padding:10px 0}
.quota tr{display:grid;grid-template-columns:1fr auto;padding:9px 0;gap:2px 16px}
.quota th,.quota td,.quota .n,.quota .s{width:auto;padding:0}
.quota th{white-space:nowrap}
.quota .n{text-align:right}.quota .g{grid-column:1/-1;grid-row:2;padding:7px 0 8px}.quota .s{grid-column:1/-1;color:var(--dim)}
.routes th{width:45%;padding-right:12px}
}
"""


def _esc(val: object) -> str:
    return html.escape(str(val), quote=True)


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


def load_config(config_path: str | pathlib.Path | None = None) -> dict:
    explicit = config_path is not None
    env_cfg = os.environ.get("CPTN_FLEET_CONFIG")
    cfg_root = pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or pathlib.Path.home() / ".config")
    path = pathlib.Path(
        config_path or env_cfg or cfg_root / "cptn-fleet/config.json"
    ).expanduser()
    data: dict = {}
    if path.is_file():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError(f"config must be a JSON object: {path}")
        data = loaded
    elif explicit:
        raise FileNotFoundError(f"config file not found: {path}")
    state_root = pathlib.Path(
        os.environ.get("XDG_STATE_HOME") or pathlib.Path.home() / ".local/state"
    )
    state_dir = pathlib.Path(
        data.get("stateDir")
        or os.environ.get("CPTN_FLEET_STATE_DIR")
        or state_root / "cptn-fleet"
    ).expanduser()
    queue_raw = os.environ.get("CPTN_FLEET_QUEUE_PATH") or data.get("queuePath") or ""
    out_raw = os.environ.get("CPTN_FLEET_HTML_PATH") or data.get("outputHtmlPath") or ""
    cache_raw = os.environ.get("CPTN_FLEET_CACHE_PATH") or data.get("cachePath") or ""
    return {
        "queuePath": pathlib.Path(queue_raw).expanduser() if queue_raw else None,
        "outputHtmlPath": pathlib.Path(out_raw or state_dir / "fleet-status.html").expanduser(),
        "cachePath": pathlib.Path(
            cache_raw or state_dir / "fleet-monitor-last.json"
        ).expanduser(),
        "timezone": os.environ.get("CPTN_FLEET_TZ") or data.get("timezone") or "UTC",
        "repoOwner": (
            os.environ.get("CPTN_FLEET_REPO_OWNER") or data.get("repoOwner") or ""
        ).strip(),
        "trackedItems": list(data.get("trackedItems") or []),
        "extraLinks": list(data.get("extraLinks") or []),
    }


def _host_label(key: str) -> str:
    return key.replace("_", " ").replace("-", " ").title() if key else "Host"


def _pr_link(owner: str, repo: str, num: str, label: str | None = None) -> str:
    text = _esc(label or f"{repo} #{num}")
    if not (owner and repo and SAFE_NAME_RE.match(owner) and SAFE_NAME_RE.match(repo)):
        return text
    url = _esc(f"https://github.com/{owner}/{repo}/pull/{num}")
    return f'<a href="{url}" target="_blank" rel="noopener">{text}</a>'


def inline(text: str, repo: str | None = None, repo_owner: str = "") -> str:
    """Escape text and render `code` spans and validated PR links."""
    out: list[str] = []
    pos = 0
    for m in INLINE_RE.finditer(text):
        out.append(_esc(text[pos : m.start()]))
        pos = m.end()
        if m["code"]:
            out.append(f"<code>{_esc(m['code'])}</code>")
        elif m["unum"]:
            out.append(_pr_link(m["uowner"], m["urepo"], m["unum"]))
        elif m["rrepo"] == "PR":
            label = f"PR #{m['rnum']}"
            out.append(_pr_link(repo_owner, repo, m["rnum"], label) if repo else label)
        else:
            out.append(_pr_link(repo_owner, m["rrepo"], m["rnum"]))
    out.append(_esc(text[pos:]))
    return "".join(out)


def parse_queue_tables(md: str) -> tuple[list[dict], list[dict]]:
    """Return bold-goal rows and additional/tracked rows from queue markdown."""
    bold_rows: list[dict] = []
    extra_rows: list[dict] = []
    current = ""
    for raw in md.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            current = line[3:].strip()
            continue
        if not line.startswith("|") or line.startswith(("| -", "| # ", "| Work ", "| Thread ")):
            continue
        parts = [c.strip() for c in line.strip("|").split("|")]
        if len(parts) == 5 and parts[0].isdigit():
            bold_rows.append({"name": parts[1], "host": parts[2], "state": parts[3]})
        elif len(parts) == 4 and current.startswith("Additional"):
            extra_rows.append({"name": parts[0], "host": "", "state": parts[2]})
        elif len(parts) == 4 and current.startswith("Tracked"):
            extra_rows.append({"name": parts[0], "host": parts[1], "state": parts[2]})
    return bold_rows, extra_rows


def stage_of(state: str) -> str:
    s = state.lower()
    if s.startswith("pr-open") or "ready-for-captain" in s or "ready-to-merge" in s:
        if re.search(r"ready[- ]for[- ](?:captain(?:\s+merge)?|merge)|ready-to-merge", s):
            return "merge"
        for tag, stage in (
            ("[fixes-queued]", "fix"),
            ("[ready-for-recheck]", "recheck"),
            ("[hold", "hold"),
        ):
            if tag in s:
                return stage
        return "review"
    if s.startswith("merged"):
        return "deploy" if re.search(r"\bnot (deployed|activated)\b", s) else "finished"
    if s.startswith(("done", "abandoned")):
        return "finished"
    if s.startswith(("running", "stopping", "waiting")):
        return "running"
    return "later"


def _entry(row: dict, repo_owner: str) -> str:
    state = str(row.get("state") or "")
    name_raw = str(row.get("name") or row.get("work") or "")
    head, _, text = state.partition(":")
    text = (text or head).strip()
    m = PR_HEAD_RE.match(text)
    repo = row.get("repo") or (None if ":" in name_raw and not (m and m["repo"]) else name_raw)
    host = str(row.get("host") or "").strip()
    facts = [_host_label(host)] if host else []
    if m:
        repo = m["repo"] or repo or name_raw.split(":")[0]
        name = _pr_link(m["owner"] or repo_owner, repo, m["num"])
        facts += [f.strip() for f in (m["facts"] or "").split(",") if f.strip()]
        text = text[m.end() :]
    else:
        name = _esc(name_raw)
        if head.lower().startswith("abandoned"):
            facts.append("abandoned")
    meta = inline(", ".join(facts), repo=repo, repo_owner=repo_owner)
    fact_html = f'<p class="facts">{meta}</p>' if meta else ""
    return (
        f'<li><div class="name">{name}</div><div class="body">'
        f"<p>{inline(text, repo=repo, repo_owner=repo_owner)}</p>{fact_html}</div></li>"
    )


def _section(title: str, rows: list[str], lead: str = "") -> str:
    if not rows:
        return ""
    lead_html = f'<p class="lead">{_esc(lead)}</p>' if lead else ""
    return (
        f"<section><h2>{_esc(title)} <span>{len(rows)}</span></h2>"
        f'{lead_html}<ul class="work">{"".join(rows)}</ul></section>'
    )


def _clock(measured: datetime, minutes: int | None) -> str | None:
    if minutes is None:
        return None
    at = measured + timedelta(minutes=minutes)
    return at.strftime("%H:%M") if at.date() == measured.date() else at.strftime("%a %H:%M")


def _extract_hosts(monitor: dict) -> dict[str, dict]:
    hosts = monitor.get("hosts")
    if isinstance(hosts, dict):
        return {str(k): v for k, v in hosts.items() if isinstance(v, dict)}
    return {str(k): v for k, v in monitor.items() if isinstance(v, dict) and "threads" in v}


def _fmt_until(raw: object, tz: ZoneInfo) -> str:
    try:
        return f" until {datetime.fromisoformat(str(raw).replace('Z', '+00:00')).astimezone(tz):%a %H:%M}"
    except ValueError:
        return ""


def _google_hold_notes(pool: dict, tz: ZoneInfo) -> list[str]:
    notes: list[str] = []
    seen: set[str] = set()
    for model, cd in sorted((pool.get("model_cooldowns") or {}).items()):
        seen.add(model)
        short, mins = model.removeprefix("gemini-"), cd.get("minutes_to_reset")
        if isinstance(mins, int):
            notes.append(
                f"{short} used up ({mins // 60}h)" if mins >= 60 else f"{short} used up ({mins}m)"
            )
        else:
            until = _fmt_until(cd.get("cooldown_until"), tz) if cd.get("cooldown_until") else ""
            notes.append(f"{short} used up{until}")
    for model, until in sorted((pool.get("blocked_models") or {}).items()):
        if model not in seen:
            notes.append(f"{model.removeprefix('gemini-')} used up{_fmt_until(until, tz)}")
    return notes


def pool_rows(pools: dict, measured: datetime, tz: ZoneInfo) -> list[dict]:
    """Describe each quota pool by the window nearest to its stop limit."""
    names = (
        ("codex", "Codex", "weekly"),
        ("claude", "Claude", "weekly"),
        ("agy_gemini", "Gemini (Antigravity)", "weekly"),
        ("agy_claude", "Claude (Antigravity)", "weekly"),
        ("google", "Google, paid", None),
    )
    rows = []
    for key, name, week in names:
        p = pools.get(key) or {}
        stops = p.get("stop_limit") or {}
        hold_notes: list[str] = []
        if week is None:
            spent, day_usd = p.get("spent_usd"), p.get("day_usd") or 100.0
            wins = [
                ("of today's budget", p.get("pct"), stops.get("pct", 5), p.get("min_to_reset"))
            ]
            details = []
            if isinstance(spent, (int, float)) and not isinstance(spent, bool):
                details.append(f"${spent:.2f} of ${day_usd:.0f} spent today")
            if p.get("cache_pct") is not None:
                details.append(f"{p['cache_pct']}% cache hit")
            hold_notes = _google_hold_notes(p, tz)
            detail = ", ".join([*details, *hold_notes])
        else:
            wins = [
                (
                    "of 5 hours",
                    p.get("five_hour"),
                    stops.get("five_hour", 30),
                    p.get("five_hour_min_to_reset"),
                ),
                ("of the week", p.get(week), stops.get(week, 30), p.get("weekly_min_to_reset")),
            ]
            detail = ""
        known = [w for w in wins if w[1] is not None]
        if not known:
            rows.append(
                {
                    "name": name,
                    "pct": None,
                    "stop": 0,
                    "left": "Not known",
                    "state": "The last check got no answer.",
                    "open": False,
                    "at": None,
                }
            )
            continue
        near = min(known, key=lambda w: w[1] - w[2])
        others = [f"{w[1]}% {w[0]}" for w in known if w is not near]
        at = _clock(measured, near[3])
        if p.get("healthy"):
            state = "Takes new work (partial)" if hold_notes else "Takes new work"
        elif p.get("continue_ok"):
            state = f"Running work only, new work at {at}" if at else "Running work only"
        else:
            state = f"Stopped until {at}" if at else "Stopped, no reset time known"
        rows.append(
            {
                "name": name,
                "pct": max(0, min(100, near[1])),
                "stop": max(0, min(100, near[2])),
                "left": f"{near[1]}% {near[0]}",
                "state": state,
                "detail": ", ".join(x for x in [*others, detail] if x),
                "open": bool(p.get("healthy")),
                "at": at,
                "minutes": near[3],
            }
        )
    return rows


def _pool_table(rows: list[dict]) -> str:
    out = []
    for r in rows:
        gauge = ""
        if r["pct"] is not None:
            aria = _esc(f"{r['left']} left, stops at {r['stop']}%")
            shut = "" if r["open"] else " shut"
            gauge = (
                f'<div class="gauge{shut}" role="img" aria-label="{aria}">'
                f'<i style="width:{r["pct"]}%"></i><b style="left:{r["stop"]}%"></b></div>'
            )
        detail = f'<small>{_esc(r["detail"])}</small>' if r.get("detail") else ""
        out.append(
            f'<tr><th scope="row">{_esc(r["name"])}</th><td class="g">{gauge}</td>'
            f'<td class="n">{_esc(r["left"])}{detail}</td><td class="s">{_esc(r["state"])}</td></tr>'
        )
    return (
        "<section><h2>Quota left</h2>"
        '<p class="lead">The mark on each bar is the stop limit. Work stops when the bar is at or below it.</p>'
        f'<table class="quota">{"".join(out)}</table></section>'
    )


def _plural(n: int, one: str, many: str) -> str:
    return f"{'No' if n == 0 else n} {one if n == 1 else many}"


def _headline(merge: int, deploy: int, running: int, pools: list[dict]) -> tuple[str, str]:
    title = f"{_plural(merge, 'PR is', 'PRs are')} ready for you to merge."
    if deploy:
        title += f" {_plural(deploy, 'merged change is', 'merged changes are')} not live yet."
    text = f"{_plural(running, 'worker runs', 'workers run')} now."
    if not running and not any(p["open"] for p in pools):
        waits = sorted(
            (p for p in pools if p.get("at") and p.get("minutes") is not None),
            key=lambda p: p["minutes"],
        )
        if waits:
            nxt = ", then ".join(f"{p['name']} at {p['at']}" for p in waits)
            text += f" All quotas are at their stop limits. They reset in this order: {nxt}."
    return title, text


def _alerts(monitor: dict) -> tuple[str, str]:
    inbox = monitor.get("mirageInbox") or {}
    items = [
        f"<li>Stop limit reached: {_esc(b.get('title', ''))} still runs on {_esc(b.get('pool', ''))}.</li>"
        for b in monitor.get("stopLimitBreaches") or []
    ]
    for key, label in ALERT_GROUPS:
        for it in inbox.get(key) or []:
            items.append(
                f"<li>{label}: <strong>{_esc(it.get('title', ''))}</strong> {_esc(it.get('preview', ''))}</li>"
            )
    top = f'<ul class="alerts">{"".join(items)}</ul>' if items else ""
    n = sum(len(inbox.get(k) or []) for k, _ in ALERT_GROUPS)
    foot = _plural(n, "new message or consult", "new messages or consults")
    if inbox.get("trackedCount"):
        foot += f" in {int(inbox['trackedCount'])} conversations"
    return top, foot + "."


def _routing_section(monitor: dict) -> str:
    labels = (
        ("review", "Reviews"),
        ("hard_code", "Hard coding"),
        ("easy_code", "Easy coding"),
        ("audit", "Audits"),
    )
    routing = monitor.get("routing") or {}
    lines = []
    if isinstance(routing, dict):
        for host_key, hmap in routing.items():
            if not isinstance(hmap, dict):
                continue
            for key, label in labels:
                models = [
                    _esc(str(c["model"]).split("/")[-1])
                    for c in hmap.get(key) or []
                    if isinstance(c, dict) and c.get("model")
                ]
                if models:
                    lines.append(
                        f'<tr><th scope="row">{_esc(f"{label} on {_host_label(str(host_key))}")}</th><td>{", then ".join(models)}</td></tr>'
                    )
    if not lines:
        return ""
    return f'<section><h2>Next model for each task</h2><table class="routes">{"".join(lines)}</table></section>'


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
    measured: datetime | None = None,
) -> str:
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        tz, tz_name = ZoneInfo("UTC"), "UTC"
    now_dt = now.astimezone(tz) if now else datetime.now(tz)
    measured_dt = measured.astimezone(tz) if measured else now_dt
    bold_rows, extra_rows = parse_queue_tables(queue_md)

    by_stage: dict[str, list[str]] = {}
    for row in bold_rows + extra_rows + list(tracked_items or []):
        by_stage.setdefault(stage_of(str(row.get("state") or "")), []).append(
            _entry(row, repo_owner)
        )

    running = [
        f'<li><div class="name">{_esc(t.get("title", ""))}</div><div class="body"><p class="facts">'
        f"{_esc(_host_label(host_key))}, {_esc(t.get('model') or t.get('provider') or '')}</p></div></li>"
        for host_key, hdata in _extract_hosts(monitor).items()
        for t in hdata.get("threads") or []
        if t.get("status") in ("running", "starting", "preparing", "queued")
        and t.get("provider") != "mirage"
    ]
    pools = pool_rows(monitor.get("pools") or {}, measured_dt, tz)
    merge, deploy = by_stage.get("merge", []), by_stage.get("deploy", [])
    title, status = _headline(len(merge), len(deploy), len(running), pools)
    top_alerts, inbox_line = _alerts(monitor)
    latest = f"<p>{inline(note, repo_owner=repo_owner)}</p>" if note else ""

    link_items = [
        f'<a href="{_esc(url)}" target="_blank" rel="noopener">{_esc(str(e.get("label") or url).strip())}</a>'
        for e in extra_links or []
        if (url := str(e.get("url") or "").strip()) and SAFE_URL_RE.match(url)
    ]
    links_sec = (
        _section(
            "Links",
            [
                f'<li><div class="name">References</div><div class="body"><p>{" · ".join(link_items)}</p></div></li>'
            ],
        )
        if link_items
        else ""
    )
    stale = by_stage.get("running", []) if not running else []
    body = [
        _section(
            "Ready to merge", merge, "Review found no open problem. These wait for your approval."
        ),
        _section("Merged, not live", deploy, "These wait to be deployed or activated."),
        _section("Running now", running),
        _section("Stopped before the end", stale),
        _pool_table(pools),
        *(_section(name, by_stage.get(key, []), lead) for key, name, lead in STAGES),
        links_sec,
        _routing_section(monitor),
    ]
    safe_title = _esc(title).replace(". ", ".<br>")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Fleet status, {now_dt:%H:%M}</title>
<style>{CSS}</style>
</head>
<body><main>
{top_alerts}<header><h1>{safe_title}</h1><p>{_esc(status)}</p>{latest}</header>
{"".join(body)}
<footer><p>{_esc(inbox_line)} Page made on {now_dt:%d %B at %H:%M}, quota read at {measured_dt:%H:%M} ({_esc(tz_name)}).</p></footer>
</main></body>
</html>
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default=None, help="Path to cptn-fleet config JSON")
    ap.add_argument(
        "--monitor-json", default=None, help="Path to fleet-monitor JSON or '-' for stdin"
    )
    ap.add_argument("--note", default=None, help="One sentence about the latest event")
    ap.add_argument("--queue", default=None, help="Override queue markdown path")
    ap.add_argument("--output", default=None, help="Override output HTML path")
    ap.add_argument("--cache", default=None, help="Override monitor cache JSON path")
    ap.add_argument("--repo-owner", default=None, help="GitHub owner for PR #N links")
    ap.add_argument("--tz", default=None, help="IANA timezone name for timestamps")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    queue_path = pathlib.Path(args.queue).expanduser() if args.queue else cfg["queuePath"]
    out_path = pathlib.Path(args.output).expanduser() if args.output else cfg["outputHtmlPath"]
    cache_path = pathlib.Path(args.cache).expanduser() if args.cache else cfg["cachePath"]
    repo_owner = args.repo_owner if args.repo_owner is not None else cfg["repoOwner"]
    tz_name = args.tz if args.tz is not None else cfg["timezone"]

    monitor: dict = {}
    measured: datetime | None = None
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
            measured = datetime.fromtimestamp(cache_path.stat().st_mtime, ZoneInfo("UTC"))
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
            measured=measured,
        ),
    )
    print(str(out_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
