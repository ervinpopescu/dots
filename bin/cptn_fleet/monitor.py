"""Parallel host scanning and fleet-monitor CLI entry point."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import pathlib
import shlex
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from . import scan as scan_mod
from .config import Config, Host, load_config, parse_host_spec
from .inbox import diff_inbox
from .pools import evaluate_pools, read_quota
from .routing import build_routing, find_stop_limit_breaches
from .scan import opt_num

SCAN_SCRIPT_PATH = pathlib.Path(scan_mod.__file__).resolve()


def _iso_z(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def _scan_cfg(host: Host, cfg: Config, *, scan_google: bool, now: datetime) -> dict:
    sessions_dir = host.google_sessions_dir or (
        str(cfg.google_sessions_dir) if host.type == "local" else None
    )
    return {
        "dbPath": host.db_path,
        "excludeThreadIds": list(cfg.exclude_thread_ids),
        "inboxProviders": list(cfg.inbox_providers),
        "inboxPrefixes": list(cfg.inbox_prefixes),
        "scanGoogle": scan_google,
        "googleSessionsDir": sessions_dir,
        "cooldownSecs": cfg.limits.cooldown_secs,
        "dayStartIso": _iso_z(now.replace(hour=0, minute=0, second=0, microsecond=0)),
        "cacheCutoffIso": _iso_z(now - timedelta(hours=24)),
        "cooldownCutoffIso": _iso_z(now - timedelta(hours=cfg.limits.cooldown_lookback_hours)),
    }


def _normalize_scan(raw: object) -> dict:
    if not isinstance(raw, dict):
        return {"error": "invalid host scan output (expected object)", "threads": []}
    raw["threads"] = (
        [t for t in raw["threads"] if isinstance(t, dict)]
        if isinstance(raw.get("threads"), list)
        else []
    )
    if "inboxRaw" in raw and not isinstance(raw["inboxRaw"], list):
        raw.pop("inboxRaw", None)
    if "googleSummary" in raw and not isinstance(raw["googleSummary"], dict):
        raw.pop("googleSummary", None)
    return raw


def scan_host(
    host: Host, cfg: Config, *, scan_google: bool = False, now: datetime | None = None
) -> dict:
    scfg = _scan_cfg(host, cfg, scan_google=scan_google, now=now or datetime.now(UTC))
    if host.type == "local":
        try:
            return _normalize_scan(scan_mod.run_scan(scfg))
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            return {"error": str(exc), "threads": []}
    if host.type != "ssh":
        return {"error": f"unsupported host type: {host.type}", "threads": []}
    if not host.target or host.target.startswith("-"):
        return {"error": f"host {host.name} invalid ssh target", "threads": []}
    try:
        proc = subprocess.run(
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=5",
                "--",
                host.target,
                "python3",
                "-",
                shlex.quote(json.dumps(scfg)),
            ],
            input=SCAN_SCRIPT_PATH.read_text(encoding="utf-8"),
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {"error": proc.stderr.strip() or f"exit {proc.returncode}", "threads": []}
        return _normalize_scan(json.loads(proc.stdout))
    except (subprocess.TimeoutExpired, OSError, ValueError) as exc:
        return {"error": str(exc), "threads": []}


def collect_scans(
    scanned: list[tuple[Host, dict]],
) -> tuple[dict[str, dict], list[dict], dict[str, float | None]]:
    hosts_data: dict[str, dict] = {}
    summaries: list[dict] = []
    spent_by_host: dict[str, float | None] = {}
    for host, hdata in scanned:
        gs = hdata.pop("googleSummary", None)
        spent_val = opt_num(gs.get("spent")) if gs else None
        if gs and not gs.get("error") and spent_val is not None:
            summaries.append(gs)
            spent_by_host[host.name] = round(spent_val, 2)
        else:
            if gs and gs.get("error"):
                hdata["googleError"] = str(gs["error"])
            spent_by_host[host.name] = None
        hosts_data[host.name] = hdata
    return hosts_data, summaries, spent_by_host


def _find_render_script() -> pathlib.Path | None:
    bin_dir = pathlib.Path(__file__).resolve().parent.parent
    for name in ("render-status.py", "executable_render-status.py"):
        candidate = bin_dir / name
        if candidate.is_file():
            return candidate
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Read-only fleet monitor and dynamic 5-pool quota router."
    )
    ap.add_argument("--config", default=None, help="Path to cptn-fleet config JSON")
    ap.add_argument("--no-quota", action="store_true", help="Skip quota polling and routing")
    ap.add_argument("--peek-inbox", action="store_true", help="Diff inbox without writing state")
    ap.add_argument("--no-render", action="store_true", help="Do not invoke render-status.py")
    ap.add_argument(
        "--host",
        action="append",
        default=[],
        help="Override hosts (name=local or name=ssh://target)",
    )
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    if args.host:
        cfg = replace(cfg, hosts=tuple(parse_host_spec(s) for s in args.host))
    now_dt = datetime.now(UTC)
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=min(8, max(1, len(cfg.hosts)))
    ) as pool:
        scanned = list(
            pool.map(
                lambda h: (h, scan_host(h, cfg, scan_google=not args.no_quota, now=now_dt)),
                cfg.hosts,
            )
        )
    hosts_data, summaries, spent_by_host = collect_scans(scanned)

    inbox_host = cfg.inbox_host or next(
        (h.name for h in cfg.hosts if h.type == "ssh"), cfg.hosts[0].name if cfg.hosts else ""
    )
    inbox_env_id = next(
        (h.env_id for h in cfg.hosts if h.name == inbox_host and h.env_id), cfg.inbox_env_id
    )
    inbox = (
        diff_inbox(
            hosts_data[inbox_host],
            state_path=cfg.inbox_state_path,
            env_id=inbox_env_id,
            peek=args.peek_inbox,
        )
        if inbox_host in hosts_data
        else {
            "error": "inbox host unavailable",
            "newChats": [],
            "newItems": [],
            "itemUpdates": [],
        }
    )
    for data in hosts_data.values():
        data.pop("inboxRaw", None)

    quota = (
        {}
        if args.no_quota
        else read_quota(cfg, google_summaries=summaries, spent_by_host=spent_by_host, now=now_dt)
    )
    pools = {} if args.no_quota else evaluate_pools(quota, limits=cfg.limits, now=now_dt)
    routing = (
        {}
        if args.no_quota
        else build_routing(pools, hosts=cfg.hosts, hosts_data=hosts_data, limits=cfg.limits)
    )
    breaches = (
        [] if args.no_quota else find_stop_limit_breaches(hosts_data, pools, limits=cfg.limits)
    )
    raw_json = json.dumps(
        {
            "measuredAt": _iso_z(now_dt),
            "hosts": hosts_data,
            "inbox": inbox,
            "quota": quota,
            "pools": pools,
            "routing": routing,
            "stopLimitBreaches": breaches,
        },
        indent=2,
    )
    print(raw_json)
    if args.no_quota or args.no_render or (render_script := _find_render_script()) is None:
        return 0
    cmd = [sys.executable, str(render_script), "--monitor-json", "-"]
    if args.config:
        cmd.extend(["--config", args.config])
    try:
        proc = subprocess.run(
            cmd, input=raw_json, capture_output=True, text=True, timeout=15, check=False
        )
        if proc.returncode != 0:
            print(
                f"warning: render failed: {proc.stderr.strip() or f'exit {proc.returncode}'}",
                file=sys.stderr,
            )
            return proc.returncode
    except (subprocess.TimeoutExpired, OSError) as exc:
        print(f"warning: render failed: {exc}", file=sys.stderr)
        return 1
    return 0
