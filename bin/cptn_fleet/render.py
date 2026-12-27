"""Render the fleet status page directly as escaped Markdown."""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import Limits, atomic_write_text, load_config
from .scan import num_int, opt_num, parse_iso_utc

MAX_QUOTA_AGE_SECONDS = Limits().max_quota_age_seconds
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
SAFE_PATH_RE = re.compile(r"^/[^\s()<>\"'`\[\]]+$")
SAFE_HTTPS_RE = re.compile(r"^https://[^\s()<>\"'`\[\]]+$")
MD_ESC_RE = re.compile(r"([\\`*_[\]<>|$~])")
PR_HEAD_RE = re.compile(
    r"^(?:\[[^\]]+\]\s+)*(?:draft\s+)?PR #(?P<num>\d+)"
    r"(?:\s+https://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)/pull/\d+)?"
    r"\s*(?:\((?P<facts>[^)]*)\))?[.,;:]?\s*"
)
INLINE_RE = re.compile(
    r"`(?P<code>[^`]+)`"
    r"|(?<![A-Za-z0-9(\[/\"'!])https://github\.com/(?P<uowner>[A-Za-z0-9_.-]+)/(?P<urepo>[A-Za-z0-9_.-]+)/pull/(?P<unum>\d+)"
    r"|(?<![A-Za-z0-9(\[/\"'!])(?P<hurl>https://[^\s()<>\]]+)"
    r"|(?P<rrepo>\b[A-Za-z][\w-]+) #(?P<rnum>\d+)\b"
)
READY_MERGE_RE = re.compile(
    r"(?<!not )(?<!was )\bready[- ](?:to[- ]merge|for[- ](?:captain(?:\s+merge)?|merge))\b"
)
HOLD_RE = re.compile(r"(?:\[hold\b|(?<!not )\bon[- ]hold\b|^hold\b)")
SEP_CELL_RE = re.compile(r"^:?-{1,}:?$")
STAGES = (
    ("ci", "Read, CI still runs", 'These go to "Ready to merge" when all checks are green.'),
    ("fix", "Fixes to make", "The PR's own worker makes these."),
    ("recheck", "Fixed, review checks again", ""),
    ("review", "Waiting for the first review", ""),
    ("hold", "On hold", ""),
    ("later", "Paused or not started", ""),
    ("finished", "Finished", ""),
)
POOL_NAMES = (
    ("codex", "Codex", "weekly"),
    ("claude", "Claude", "weekly"),
    ("agy_gemini", "Gemini (Antigravity)", "weekly"),
    ("agy_claude", "Claude (Antigravity)", "weekly"),
    ("google", "Google, paid", None),
)
ALERT_GROUPS = (
    ("newItems", "New item"),
    ("itemUpdates", "Item updated"),
    ("newChats", "Chat message"),
)


def _esc_plain(val: object) -> str:
    return MD_ESC_RE.sub(r"\\\1", re.sub(r"[\r\n]+", " ", str(val)))


def esc_md(val: object) -> str:
    """Escape Markdown syntax characters and collapse newlines to spaces."""
    return _esc_plain(val).strip()


def _code_span(text: str) -> str:
    clean = re.sub(r"[\r\n]+", " ", text).replace("|", r"\|")
    fence = "`" * (max((len(m.group(0)) for m in re.finditer(r"`+", clean)), default=0) + 1)
    pad = " " if clean.startswith("`") or clean.endswith("`") else ""
    return f"{fence}{pad}{clean}{pad}{fence}"


def _host_label(key: str) -> str:
    return key.replace("_", " ").replace("-", " ").title() if key else "Host"


def _pr_link(owner: str, repo: str, num: str, label: str | None = None) -> str:
    text = esc_md(label or f"{repo} #{num}")
    if not (owner and repo and SAFE_NAME_RE.match(owner) and SAFE_NAME_RE.match(repo)):
        return text
    return f"[{text}](https://github.com/{owner}/{repo}/pull/{num})"


def inline_md(text: str, repo: str | None = None, repo_owner: str = "") -> str:
    """Escape untrusted text, keeping only code spans, https links, and absolute paths."""
    out: list[str] = []
    pos = 0
    for m in INLINE_RE.finditer(text):
        out.append(_esc_plain(text[pos : m.start()]))
        pos = m.end()
        if code := m["code"]:
            if SAFE_PATH_RE.match(code):
                name = esc_md(code.rsplit("/", 1)[-1] or code)
                out.append(f"[{name}]({code})")
            else:
                out.append(_code_span(code))
        elif m["unum"]:
            out.append(_pr_link(m["uowner"], m["urepo"], m["unum"]))
        elif m["hurl"]:
            url = m["hurl"].rstrip(".,;:")
            esc_tail = _esc_plain(m["hurl"][len(url) :])
            if SAFE_HTTPS_RE.match(url):
                out.append(f"[{esc_md(url)}]({url}){esc_tail}")
            else:
                out.append(_esc_plain(m["hurl"]))
        elif m["rrepo"] == "PR":
            label = f"PR #{m['rnum']}"
            out.append(_pr_link(repo_owner, repo, m["rnum"], label) if repo else esc_md(label))
        elif repo_owner and SAFE_NAME_RE.match(m["rrepo"]):
            out.append(_pr_link(repo_owner, m["rrepo"], m["rnum"]))
        else:
            out.append(esc_md(m.group(0)))
    out.append(_esc_plain(text[pos:]))
    return "".join(out).strip()


def parse_queue_tables(md: str) -> tuple[list[dict], list[dict]]:
    bold, extra, current, in_body = [], [], "", False
    for raw in md.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            current, in_body = line[3:].strip(), False
            continue
        if not line.startswith("|"):
            in_body = False
            continue
        parts = [c.strip() for c in line.strip("|").split("|")]
        if parts and all(SEP_CELL_RE.match(p) for p in parts):
            in_body = True
            continue
        if not in_body:
            continue
        if len(parts) == 5 and parts[0].isdigit():
            bold.append({"name": parts[1], "host": parts[2], "state": parts[3]})
        elif len(parts) == 4 and current.startswith("Additional"):
            extra.append({"name": parts[0], "host": "", "state": parts[2]})
        elif len(parts) == 4 and current.startswith("Tracked"):
            extra.append({"name": parts[0], "host": parts[1], "state": parts[2]})
    return bold, extra


def stage_of(state: str) -> str:
    s = state.lower().strip()
    if s.startswith("merged"):
        return "deploy" if re.search(r"\bnot (deployed|activated)\b", s) else "finished"
    if s.startswith(("done", "abandoned")):
        return "finished"
    if s.startswith("pr-open"):
        if READY_MERGE_RE.search(s) and not HOLD_RE.search(s):
            return "merge"
        for tag, stage in (
            ("[ci]", "ci"),
            ("[fixes-queued]", "fix"),
            ("[ready-for-recheck]", "recheck"),
        ):
            if tag in s:
                return stage
        return "hold" if HOLD_RE.search(s) else "review"
    if HOLD_RE.search(s):
        return "hold"
    if READY_MERGE_RE.search(s) and not s.startswith(("paused", "blocked", "later")):
        return "merge"
    return "running" if s.startswith(("running", "stopping", "waiting")) else "later"


def _item(head_md: str, body_md: str = "", facts_md: str = "") -> str:
    line = f"- **{head_md}**" + (f" {body_md}" if body_md else "")
    return f"{line}  \n  *{facts_md}*" if facts_md else line


def _entry(row: dict, repo_owner: str) -> str | None:
    state, name_raw = str(row.get("state") or "").strip(), str(row.get("name") or "").strip()
    if not state and not name_raw:
        return None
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
        text = text[m.end() :].lstrip(" ,.;:")
        if text:
            text = text[:1].upper() + text[1:]
        elif ":" in name_raw:
            text = name_raw.split(":", 1)[1].strip() + "."
    else:
        name = esc_md(name_raw)
        if head.lower().startswith("abandoned"):
            facts.append("abandoned")
    body = inline_md(text, repo, repo_owner) if text else ""
    facts_s = inline_md(", ".join(facts), repo, repo_owner) if facts else ""
    return _item(name, body, facts_s)


def _section(title: str, items: list[str], lead: str = "", *, count: bool = True) -> str:
    clean = [x for x in items if x]
    if not clean:
        return ""
    heading = f"## {esc_md(title)} ({len(clean)})" if count else f"## {esc_md(title)}"
    parts = [heading]
    if lead:
        parts.append(lead)
    parts.append("\n".join(clean))
    return "\n\n".join(parts)


def _clock(measured: datetime, minutes: int | None, tz: ZoneInfo) -> str | None:
    if minutes is None:
        return None
    base = (measured.replace(tzinfo=UTC) if measured.tzinfo is None else measured).astimezone(tz)
    at = (base.astimezone(UTC) + timedelta(minutes=minutes)).astimezone(tz)
    return at.strftime("%H:%M") if at.date() == base.date() else at.strftime("%a %H:%M")


def _parse_ts(raw: object, tz: ZoneInfo) -> datetime | None:
    dt = parse_iso_utc(raw)
    return dt.astimezone(tz) if dt is not None else None


def _google_details(
    p: dict, stops: dict, tz: ZoneInfo
) -> tuple[list, list[str], list[str], list[str], bool]:
    spent, day, stop_pct = (
        opt_num(p.get("spent_usd")),
        opt_num(p.get("day_usd")),
        num_int(stops.get("pct")),
    )
    wins = [
        (
            "of today's budget",
            num_int(p.get("pct")),
            5 if stop_pct is None else stop_pct,
            num_int(p.get("min_to_reset")),
            None,
        )
    ]
    details: list[str] = []
    if spent is not None:
        details.append(
            f"${spent:.2f} of ${day:.0f} spent today"
            if day is not None
            else f"${spent:.2f} spent today"
        )
    if p.get("cache_pct") is not None:
        details.append(f"{p['cache_pct']}% cache hit")
    missing = sorted(str(h) for h, v in (p.get("spent_by_host") or {}).items() if v is None)
    incomplete = bool(missing) or p.get("spend_complete") is False
    if missing:
        details.append(f"spend missing for {', '.join(_host_label(h) for h in missing)}")
    elif incomplete:
        details.append("host spend incomplete")
    holds: list[str] = []
    for model, cd in sorted((p.get("model_cooldowns") or {}).items()):
        short, mins = str(model).removeprefix("gemini-"), num_int(cd.get("minutes_to_reset"))
        if mins is not None:
            holds.append(
                f"{short} used up ({mins // 60}h)" if mins >= 60 else f"{short} used up ({mins}m)"
            )
        else:
            dt = _parse_ts(cd.get("cooldown_until"), tz)
            holds.append(f"{short} used up" + (f" until {dt:%a %H:%M}" if dt else ""))
    return wins, [*details, *holds], holds, missing, incomplete


def pool_rows(
    pools: dict,
    measured: datetime,
    tz: ZoneInfo,
    *,
    data_stale: bool = False,
    sample_dt: datetime | None = None,
) -> list[dict]:
    rows = []
    for key, name, week in POOL_NAMES:
        p = pools.get(key) or {}
        stops = p.get("stop_limit") or {}
        if week is None:
            wins, extra, holds, missing, incomplete = _google_details(p, stops, tz)
        else:
            s_5h, s_wk = num_int(stops.get("five_hour")), num_int(stops.get("weekly"))
            wins = [
                (
                    "of 5 hours",
                    num_int(p.get("five_hour")),
                    30 if s_5h is None else s_5h,
                    num_int(p.get("five_hour_min_to_reset")),
                    num_int(stops.get("start_five_hour")),
                ),
                (
                    "of the week",
                    num_int(p.get(week)),
                    30 if s_wk is None else s_wk,
                    num_int(p.get("weekly_min_to_reset")),
                    None,
                ),
            ]
            extra, holds, missing, incomplete = [], [], [], False
        pool_dt = _parse_ts(p.get("measuredAt"), tz) or sample_dt
        stale = data_stale or p.get("usable") is False or bool(p.get("stale"))
        known = [w for w in wins if w[1] is not None]
        near = min(known, key=lambda w: w[1] - w[2]) if known else None
        left_parts = (
            ([f"{near[1]}% {near[0]}"] + [f"{w[1]}% {w[0]}" for w in known if w is not near])
            if near
            else ["Not known"]
        )
        open_ok, at, reset_mins = False, None, None
        if stale or near is None:
            state = (
                (
                    f"No current data (last: {pool_dt:%Y-%m-%d %H:%M})"
                    if pool_dt
                    else "No current data"
                )
                if stale
                else "The last check got no answer."
            )
        else:
            reset_mins = near[3]
            if p.get("healthy"):
                state, open_ok = ("Takes new work (partial)" if holds else "Takes new work"), True
            elif p.get("continue_ok"):
                if incomplete:
                    lbl = ", ".join(_host_label(h) for h in missing) if missing else "host"
                    state, reset_mins = f"Running work only, spend missing ({lbl})", None
                else:
                    if blockers := [w for w in known if w[4] is not None and w[1] < w[4]]:
                        reset_mins = blockers[0][3]
                    at = _clock(measured, reset_mins, tz)
                    state = f"Running work only, new work at {at}" if at else "Running work only"
            else:
                if breached := [w for w in known if w[1] <= w[2]]:
                    with_mins = [w for w in breached if w[3] is not None]
                    reset_mins = max(with_mins, key=lambda w: w[3])[3] if with_mins else None
                at = _clock(measured, reset_mins, tz)
                state = f"Stopped until {at}" if at else "Stopped, no reset time known"
            at = _clock(measured, reset_mins, tz)
        rows.append(
            {
                "name": name,
                "left": ", ".join([*left_parts, *extra]),
                "state": state,
                "open": open_ok,
                "at": at,
                "minutes": reset_mins,
            }
        )
    return rows


def _plural(n: int, one: str, many: str) -> str:
    return f"{'No' if n == 0 else n} {one if n == 1 else many}"


def _table(headers: tuple[str, ...], rows: list[tuple[str, ...]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    lines += ["| " + " | ".join(c for c in r) + " |" for r in rows]
    return "\n".join(lines)


def _headline(merge: int, deploy: int, running: int, pools: list[dict]) -> tuple[str, str]:
    title = f"{_plural(merge, 'PR is', 'PRs are')} ready for you to merge."
    if deploy:
        title += f" {_plural(deploy, 'merged change is', 'merged changes are')} not live yet."
    text = f"{_plural(running, 'worker runs', 'workers run')} now."
    if (
        not running
        and not any(p["open"] for p in pools)
        and (
            waits := sorted(
                (p for p in pools if p.get("at") and p.get("minutes") is not None),
                key=lambda p: p["minutes"],
            )
        )
    ):
        nxt = ", then ".join(f"{p['name']} at {p['at']}" for p in waits)
        text += f" All quotas are at their stop limits. They reset in this order: {nxt}."
    return title, text


def _alerts(data: dict, *, data_stale: bool, queue_error: str | None) -> tuple[str, str]:
    inbox = data["inbox"]
    items = [
        f"- Stop limit reached: {esc_md(b.get('title', ''))} still runs on {esc_md(b.get('pool', ''))}."
        for b in (() if data_stale else data["stopLimitBreaches"])
    ]
    if inbox.get("error"):
        items.append(f"- Inbox scan error: {esc_md(inbox['error'])}")
    if queue_error:
        items.append(f"- Queue file error: {esc_md(queue_error)}")
    n = 0
    for key, label in ALERT_GROUPS:
        for it in inbox.get(key) or ():
            n += 1
            title, preview = esc_md(it.get("title", "")), esc_md(it.get("preview", ""))
            items.append(f"- {label}: **{title}** {preview}".rstrip())
    foot = _plural(n, "new inbox update", "new inbox updates")
    if tc := num_int(inbox.get("trackedCount")):
        foot += f" in {_plural(tc, 'conversation', 'conversations')}"
    return ("\n".join(items) if items else ""), foot + "."


def _as_dict(v: object) -> dict:
    return v if isinstance(v, dict) else {}


def _as_dicts(v: object) -> list[dict]:
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _normalize_monitor(raw: dict) -> dict:
    hosts = {
        str(k): (
            v if isinstance(v, dict) else {"error": "invalid host payload (expected object)"}
        )
        for k, v in _as_dict(raw.get("hosts")).items()
    }
    return {
        "measuredAt": raw.get("measuredAt"),
        "hosts": {k: {**v, "threads": _as_dicts(v.get("threads"))} for k, v in hosts.items()},
        "inbox": _as_dict(raw.get("inbox")),
        "pools": _as_dict(raw.get("pools")),
        "routing": {str(k): _as_dict(v) for k, v in _as_dict(raw.get("routing")).items()},
        "stopLimitBreaches": _as_dicts(raw.get("stopLimitBreaches")),
    }


def render_markdown(
    monitor: dict,
    *,
    note: str | None = None,
    queue_md: str = "",
    queue_error: str | None = None,
    repo_owner: str = "",
    tz_name: str = "UTC",
    tracked_items: list[dict] | None = None,
    extra_links: list[dict] | None = None,
    inbox_providers: list[str] | tuple[str, ...] = (),
    now: datetime | None = None,
    measured: datetime | None = None,
) -> str:
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        tz, tz_name = ZoneInfo("UTC"), "UTC"
    now_dt = (
        (now.replace(tzinfo=UTC) if now.tzinfo is None else now).astimezone(tz)
        if now
        else datetime.now(tz)
    )
    data = _normalize_monitor(monitor)
    sample_dt = _parse_ts(data["measuredAt"], tz) or (
        (measured.replace(tzinfo=UTC) if measured.tzinfo is None else measured).astimezone(tz)
        if measured
        else None
    )
    measured_dt = sample_dt or now_dt
    data_stale = (
        sample_dt is not None
        and (now_dt.astimezone(UTC) - sample_dt.astimezone(UTC)).total_seconds()
        > MAX_QUOTA_AGE_SECONDS
    )

    bold_rows, extra_rows = parse_queue_tables(queue_md)
    by_stage: dict[str, list[str]] = {}
    for row in bold_rows + extra_rows + list(tracked_items or ()):
        if rendered := _entry(row, repo_owner):
            by_stage.setdefault(stage_of(str(row.get("state") or "")), []).append(rendered)

    excluded = set(inbox_providers or ())
    running, attention = [], []
    for hkey, hdata in data["hosts"].items():
        hlabel = esc_md(_host_label(hkey))
        if hdata.get("error"):
            attention.append(
                _item(hlabel, f"Host error: {esc_md(hdata['error'])}", "unreachable")
            )
        if hdata.get("googleError"):
            attention.append(
                _item(
                    hlabel, f"Spend unknown: {esc_md(hdata['googleError'])}", "paid pool closed"
                )
            )
        for t in hdata["threads"]:
            if t.get("provider") in excluded:
                continue
            st = str(t.get("status") or "")
            alerts = [str(a) for a in t.get("alerts") or () if a]
            who = esc_md(f"{_host_label(hkey)}, {t.get('model') or t.get('provider') or ''}")
            tname = esc_md(t.get("title", ""))
            if st in ("running", "starting", "preparing", "queued"):
                running.append(_item(tname, facts_md=f"{who}, queued" if st == "queued" else who))
            if st in ("failed", "interrupted") or alerts:
                attention.append(
                    _item(
                        tname, esc_md("; ".join(alerts) if alerts else st), f"{who}, {esc_md(st)}"
                    )
                )

    pools = pool_rows(data["pools"], measured_dt, tz, data_stale=data_stale, sample_dt=sample_dt)
    merge, deploy = by_stage.get("merge", []), by_stage.get("deploy", [])
    title, status = _headline(len(merge), len(deploy), len(running), pools)
    top_alerts, inbox_line = _alerts(data, data_stale=data_stale, queue_error=queue_error)
    blocks = [
        b
        for b in (
            top_alerts,
            f"# {title}",
            status,
            inline_md(note, repo_owner=repo_owner) if note else "",
        )
        if b
    ]
    blocks.extend(
        s
        for s in (
            _section(
                "Needs attention", attention, "Failed, interrupted, or quota-alert threads."
            ),
            _section(
                "Ready to merge",
                merge,
                "The review found no open problem. These wait for your approval.",
            ),
            _section("Merged, not live", deploy, "These wait to be deployed or activated."),
            _section("Running now", running),
            _section(
                "Stopped before the end", by_stage.get("running", []) if not running else []
            ),
            "## Quota left\n\n"
            + _table(
                ("Provider", "Left", "State"),
                [(esc_md(r["name"]), esc_md(r["left"]), esc_md(r["state"])) for r in pools],
            ),
            *(_section(name, by_stage.get(key, []), lead) for key, name, lead in STAGES),
        )
        if s
    )
    links = []
    for e in extra_links or ():
        url, label = str(e.get("url") or "").strip(), str(e.get("label") or "").strip()
        if SAFE_HTTPS_RE.match(url) or SAFE_PATH_RE.match(url):
            links.append(f"[{esc_md(label or url)}]({url})")
    if links:
        blocks.append(_section("Links", [_item("References", " · ".join(links))], count=False))
    if not data_stale:
        labels = (
            ("review", "Reviews"),
            ("hard_code", "Hard coding"),
            ("easy_code", "Easy coding"),
            ("audit", "Audits"),
        )
        route_rows = [
            (esc_md(f"{label} on {_host_label(hkey)}"), esc_md(", then ".join(models)))
            for hkey, hmap in data["routing"].items()
            for key, label in labels
            if (
                models := [
                    str(c["model"]).split("/")[-1] for c in hmap.get(key) or () if c.get("model")
                ]
            )
        ]
        if route_rows:
            blocks.append(
                "## Next model for each task\n\n" + _table(("Task", "Model"), route_rows)
            )
    blocks.append(
        f"{esc_md(inbox_line)} Page made on {now_dt:%d %B at %H:%M}, "
        f"quota read at {measured_dt:%Y-%m-%d %H:%M} ({esc_md(tz_name)})."
    )
    return "\n\n".join(blocks) + "\n"


def _read_monitor_json(
    source: str | None, cache_path: pathlib.Path
) -> tuple[dict, datetime | None] | None:
    if not source and not cache_path.is_file():
        return {}, None
    try:
        raw = (
            sys.stdin.read()
            if source == "-"
            else pathlib.Path(source or cache_path).read_text(encoding="utf-8")
        )
        if source == "-" and not raw.strip():
            return {}, None
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise TypeError("expected JSON object")
    except (OSError, ValueError, TypeError) as exc:
        if source:
            print(f"error: failed to read monitor JSON: {exc}", file=sys.stderr)
            return None
        print(f"warning: ignoring unreadable cache {cache_path}: {exc}", file=sys.stderr)
        return {}, None
    if source:
        atomic_write_text(cache_path, json.dumps(obj, indent=2) + "\n")
        return obj, None
    return obj, datetime.fromtimestamp(cache_path.stat().st_mtime, ZoneInfo("UTC"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Render a Markdown fleet status page.")
    ap.add_argument("--config", default=None, help="Path to cptn-fleet config JSON")
    ap.add_argument(
        "--monitor-json", default=None, help="Path to fleet-monitor JSON or '-' for stdin"
    )
    ap.add_argument("--note", default=None, help="One sentence about the latest event")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    if (loaded := _read_monitor_json(args.monitor_json, cfg.cache_path)) is None:
        return 1
    monitor, measured = loaded
    queue_md, queue_error = "", None
    if cfg.queue_path and cfg.queue_path.is_file():
        try:
            queue_md = cfg.queue_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"warning: ignoring unreadable queue {cfg.queue_path}: {exc}", file=sys.stderr)
            queue_error = str(exc)
    atomic_write_text(
        cfg.output_md_path,
        render_markdown(
            monitor,
            note=args.note,
            queue_md=queue_md,
            queue_error=queue_error,
            repo_owner=cfg.repo_owner,
            tz_name=cfg.timezone,
            tracked_items=list(cfg.tracked_items),
            extra_links=list(cfg.extra_links),
            inbox_providers=cfg.inbox_providers,
            measured=measured,
        ),
    )
    print(str(cfg.output_md_path))
    return 0
