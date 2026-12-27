"""Task-class x pool routing table and running-thread stop-limit checks."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .config import Host, Limits
from .pools import DEFAULT_LIMITS, POOL_SPECS
from .scan import bare_model, opt_num


@dataclass(frozen=True)
class Route:
    instance_id: str
    model: str
    options: dict[str, str]
    alt: tuple[str, str, dict[str, str]] | None = None
    alt_when: str = ""
    google_fallback: bool = False
    single_thread_only: bool = False
    only_if_no_reviews_waiting: bool = False
    audit_subagent_prefix: str = ""


ROUTE_ORDER: dict[str, tuple[str, ...]] = {
    "review": ("codex", "google", "agy_gemini"),
    "hard_code": ("agy_gemini", "google", "agy_claude", "claude", "codex"),
    "easy_code": ("agy_gemini", "google", "agy_claude", "claude", "codex"),
    "audit": ("google", "agy_gemini"),
}

ROUTES: dict[tuple[str, str], Route] = {
    ("review", "codex"): Route("codex", "gpt-6.2-sol", {"reasoningEffort": "high"}),
    ("review", "google"): Route(
        "pi", "google/gemini-4-neon", {"thinking": "high"}, google_fallback=True
    ),
    ("review", "agy_gemini"): Route("pi", "antigravity/gemini-4-neon", {"thinking": "high"}),
    ("hard_code", "agy_gemini"): Route("pi", "antigravity/gemini-4-neon", {"thinking": "high"}),
    ("hard_code", "google"): Route(
        "pi", "google/gemini-4-neon", {"thinking": "high"}, google_fallback=True
    ),
    ("hard_code", "agy_claude"): Route(
        "pi",
        "antigravity/claude-sonnet-5-5",
        {"thinking": "medium"},
        alt=("antigravity", "claude-sonnet-5-5", {"thought_level": "medium"}),
        alt_when="native_agy",
        single_thread_only=True,
    ),
    ("hard_code", "claude"): Route("claudeAgent", "claude-opus-5-6", {"effort": "medium"}),
    ("hard_code", "codex"): Route(
        "codex", "gpt-6.2-sol", {"reasoningEffort": "medium"}, only_if_no_reviews_waiting=True
    ),
    ("easy_code", "agy_gemini"): Route("pi", "antigravity/gemini-helium", {"thinking": "high"}),
    ("easy_code", "google"): Route("pi", "google/gemini-helium", {"thinking": "high"}),
    ("easy_code", "agy_claude"): Route(
        "pi", "antigravity/claude-sonnet-5-5", {"thinking": "low"}, single_thread_only=True
    ),
    ("easy_code", "claude"): Route(
        "claudeAgent",
        "claude-sonnet-5-6",
        {"effort": "low"},
        alt=("pi", "claude-bridge/claude-sonnet-5-6", {"thinking": "low"}),
        alt_when="claude_easy_via_pi",
    ),
    ("easy_code", "codex"): Route(
        "codex", "gpt-6.2-sol", {"reasoningEffort": "low"}, only_if_no_reviews_waiting=True
    ),
    ("audit", "google"): Route(
        "pi",
        "google/gemini-4-neon",
        {"thinking": "medium"},
        google_fallback=True,
        audit_subagent_prefix="google",
    ),
    ("audit", "agy_gemini"): Route(
        "pi",
        "antigravity/gemini-4-neon",
        {"thinking": "medium"},
        audit_subagent_prefix="antigravity",
    ),
}


def _google_routable(pool: dict, model: str) -> bool:
    bare = bare_model(model)
    return bool(
        pool.get("key_ok")
        and not pool.get("unscoped_429")
        and bare not in (pool.get("model_cooldowns") or {})
        and not (pool.get("models") or {}).get(bare, {}).get("blocked")
    )


def _google_healthy(pool: dict, model: str) -> bool:
    models = pool.get("models") or {}
    bare = bare_model(model)
    return (
        _google_routable(pool, model)
        and bool(pool.get("healthy"))
        and (bool(models[bare].get("healthy")) if bare in models else True)
    )


def _host_spent(info: dict, host_name: str) -> float | None:
    by_host = info.get("spent_by_host")
    return opt_num(by_host.get(host_name)) if isinstance(by_host, dict) else 0.0


def _lookup_candidate(
    pool: str, host: Host, task_class: str, pools: dict, limits: Limits
) -> dict | None:
    info = pools.get(pool) or {}
    if not info.get("usable", True) or not info.get("healthy"):
        return None
    if pool == "google":
        spent = _host_spent(info, host.name)
        if spent is None or spent >= limits.google_host_start_usd:
            return None
    route = ROUTES.get((task_class, pool))
    if route is None:
        return None
    flags = {"native_agy": host.is_native_agy, "claude_easy_via_pi": host.is_claude_easy_via_pi}
    inst, model, opts = (
        route.alt
        if (route.alt and flags.get(route.alt_when))
        else (route.instance_id, route.model, route.options)
    )
    if pool == "google":
        if route.google_fallback:
            if not _google_healthy(info, "gemini-4-neon"):
                if not _google_healthy(info, "gemini-helium"):
                    return None
                model = "google/gemini-helium"
        elif not _google_healthy(info, model):
            return None
        headroom = info.get("budget_pct", info.get("pct"))
    else:
        vals = [v for v in (info.get("five_hour"), info.get("weekly")) if type(v) is int]
        headroom = min(vals) if vals else None
    spec: dict = {
        "pool": pool,
        "expiring_5h": bool(info.get("expiring_5h")),
        "max_concurrent": info.get("max_concurrent", 1),
        "headroom_pct": headroom,
        "instanceId": inst,
        "model": model,
        "options": dict(opts),
    }
    if route.single_thread_only:
        spec["single_thread_only"] = True
    if route.only_if_no_reviews_waiting:
        spec["only_if_no_reviews_waiting"] = True
    if route.audit_subagent_prefix:
        spec["subagent_model"] = {
            "instanceId": "pi",
            "model": f"{route.audit_subagent_prefix}/gemini-helium",
            "options": {"thinking": "high"},
        }
    return spec


def _is_tight(pool: str, info: dict, claude_start: int) -> bool:
    five_h, weekly = info.get("five_hour") or 0, info.get("weekly") or 0
    return {
        "agy_gemini": weekly <= 25,
        "claude": five_h <= claude_start or weekly <= 45,
        "agy_claude": five_h <= 15 or weekly <= 4,
    }.get(pool, False)


def build_routing(
    pools: dict,
    hosts: Sequence[Host] | None = None,
    *,
    hosts_data: dict[str, dict] | None = None,
    limits: Limits = DEFAULT_LIMITS,
) -> dict:
    host_list = hosts if hosts else (Host("local"),)
    claude_start = POOL_SPECS["claude"].five_hour_start or 0
    routing: dict = {}
    for host in host_list:
        if hosts_data and (hosts_data.get(host.name) or {}).get("error"):
            routing[host.name] = {tc: [] for tc in ROUTE_ORDER}
            continue
        host_map: dict = {}
        for task_class, order in ROUTE_ORDER.items():
            ranked = []
            for idx, pool in enumerate(order):
                cand = _lookup_candidate(pool, host, task_class, pools, limits)
                if cand is None:
                    continue
                exp_rank = (
                    0
                    if (cand["expiring_5h"] and not cand.get("only_if_no_reviews_waiting"))
                    else 1
                )
                ranked.append(
                    (
                        exp_rank,
                        int(_is_tight(pool, pools.get(pool) or {}, claude_start)),
                        idx,
                        cand,
                    )
                )
            ranked.sort(key=lambda item: (item[0], item[1], item[2]))
            host_map[task_class] = [c for _, _, _, c in ranked]
        routing[host.name] = host_map
    return routing


def _thread_pool(provider: str, model: str) -> str | None:
    p, m = provider.lower(), model.lower()
    if p == "codex" or m.startswith("openai-codex/"):
        return "codex"
    if p == "claudeagent" or m.startswith("claude-bridge/"):
        return "claude"
    if m.startswith("google/"):
        return "google"
    if p == "antigravity" or m.startswith("antigravity/"):
        return "agy_claude" if ("claude" in m or "gpt" in m) else "agy_gemini"
    return None


def find_stop_limit_breaches(
    hosts_data: dict[str, dict], pools: dict, *, limits: Limits = DEFAULT_LIMITS
) -> list[dict]:
    breaches = []
    for hname, data in hosts_data.items():
        for thread in data.get("threads") or ():
            if thread.get("status") not in ("running", "starting", "preparing", "queued"):
                continue
            tid = str(thread.get("threadId") or "")
            # Agents create "mcp:" thread IDs; user-created threads are not stopped.
            if not tid.startswith("mcp:"):
                continue
            model = str(thread.get("model") or "")
            pool = _thread_pool(str(thread.get("provider") or ""), model)
            if not pool:
                continue
            info = pools.get(pool) or {}
            if not info.get("usable", True):
                continue
            ok = bool(info.get("continue_ok", info.get("healthy")))
            if pool == "google" and ok:
                spent = _host_spent(info, hname)
                if (
                    spent is not None and spent >= limits.google_host_stop_usd
                ) or not _google_routable(info, model):
                    ok = False
            if not ok:
                breaches.append(
                    {
                        "host": hname,
                        "threadId": tid,
                        "title": thread["title"],
                        "pool": pool,
                        "model": model,
                        "poolState": info,
                    }
                )
    return breaches
