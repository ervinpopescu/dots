"""Shared configuration, frozen Limits, and atomic file writes."""

from __future__ import annotations

import json
import math
import os
import pathlib
import tempfile
from dataclasses import dataclass

DEFAULT_GOOGLE_DAILY_USD = 100.0
DEFAULT_GOOGLE_START_USD = 88.0
DEFAULT_GOOGLE_STOP_USD = 95.0
DEFAULT_GOOGLE_HOST_START_USD = 40.0
DEFAULT_GOOGLE_HOST_STOP_USD = 46.0
DEFAULT_GOOGLE_RPD = 10000
DEFAULT_GOOGLE_MODELS = ("gemini-4-neon", "gemini-helium")


@dataclass(frozen=True)
class Limits:
    expiring_5h_minutes: int = 90
    google_daily_usd: float = DEFAULT_GOOGLE_DAILY_USD
    google_start_usd: float = DEFAULT_GOOGLE_START_USD
    google_stop_usd: float = DEFAULT_GOOGLE_STOP_USD
    google_host_start_usd: float = DEFAULT_GOOGLE_HOST_START_USD
    google_host_stop_usd: float = DEFAULT_GOOGLE_HOST_STOP_USD
    google_rpd: int = DEFAULT_GOOGLE_RPD
    google_models: tuple[str, ...] = DEFAULT_GOOGLE_MODELS
    cooldown_secs: int = 600
    cooldown_lookback_hours: int = 36
    max_quota_age_seconds: int = 30 * 60


@dataclass(frozen=True)
class Host:
    name: str
    type: str = "local"
    target: str = ""
    db_path: str | None = None
    google_sessions_dir: str | None = None
    env_id: str = ""
    native_antigravity: bool | None = None
    claude_easy_via_pi: bool | None = None

    @property
    def is_native_agy(self) -> bool:
        return (
            self.type == "local" if self.native_antigravity is None else self.native_antigravity
        )

    @property
    def is_claude_easy_via_pi(self) -> bool:
        return (
            self.type == "local" if self.claude_easy_via_pi is None else self.claude_easy_via_pi
        )


@dataclass(frozen=True)
class Config:
    hosts: tuple[Host, ...]
    inbox_host: str
    inbox_env_id: str
    inbox_providers: tuple[str, ...]
    inbox_prefixes: tuple[str, ...]
    inbox_state_path: pathlib.Path
    state_dir: pathlib.Path
    exclude_thread_ids: tuple[str, ...]
    google_sessions_dir: pathlib.Path
    google_auth_path: pathlib.Path
    limits: Limits
    queue_path: pathlib.Path | None
    output_md_path: pathlib.Path
    cache_path: pathlib.Path
    timezone: str
    repo_owner: str
    tracked_items: tuple[dict, ...]
    extra_links: tuple[dict, ...]


def atomic_write_text(path: pathlib.Path, content: str) -> None:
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


def has_non_finite(obj: object) -> bool:
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, float) and not math.isfinite(cur):
            return True
        if isinstance(cur, dict):
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return False


def reject_non_finite(token: str) -> None:
    raise ValueError(f"non-finite JSON number: {token}")


def google_thresholds(
    daily: float, start: float | None, stop: float | None
) -> tuple[float, float]:
    def _pick(val: float | None, default: float, ratio: float) -> float:
        if val is not None:
            return float(val)
        return default if daily == DEFAULT_GOOGLE_DAILY_USD else round(daily * ratio, 2)

    return _pick(start, DEFAULT_GOOGLE_START_USD, 0.88), _pick(
        stop, DEFAULT_GOOGLE_STOP_USD, 0.95
    )


def parse_host_spec(spec: str) -> Host:
    if "=" not in spec:
        raise ValueError(
            f"invalid --host spec (expected name=local or name=ssh://target): {spec}"
        )
    name, rhs = (part.strip() for part in spec.split("=", 1))
    if not name or not rhs:
        raise ValueError(f"invalid --host spec: {spec}")
    if rhs == "local":
        return Host(name=name, type="local")
    if rhs.startswith("ssh://"):
        target = rhs[6:].strip()
        if not target or target.startswith("-"):
            raise ValueError(f"invalid SSH target in --host spec: {spec}")
        return Host(name=name, type="ssh", target=target)
    raise ValueError(f"unsupported --host spec (expected local or ssh://target): {spec}")


def _parse_host(raw: object) -> Host:
    if not isinstance(raw, dict) or not str(raw.get("name") or "").strip():
        raise ValueError("each host entry must be a JSON object with a name")
    return Host(
        name=str(raw["name"]).strip(),
        type=str(raw.get("type") or "local"),
        target=str(raw.get("target") or "").strip(),
        db_path=str(raw["dbPath"]) if raw.get("dbPath") else None,
        google_sessions_dir=(
            str(raw["googleSessionsDir"]) if raw.get("googleSessionsDir") else None
        ),
        env_id=str(raw.get("envId") or ""),
        native_antigravity=bool(raw["nativeAntigravity"]) if "nativeAntigravity" in raw else None,
        claude_easy_via_pi=bool(raw["claudeEasyViaPi"]) if "claudeEasyViaPi" in raw else None,
    )


def load_config(config_path: str | pathlib.Path | None = None) -> Config:
    explicit = config_path is not None
    cfg_root = pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or pathlib.Path.home() / ".config")
    raw_path = (
        config_path or os.environ.get("CPTN_FLEET_CONFIG") or cfg_root / "cptn-fleet/config.json"
    )
    path = pathlib.Path(raw_path).expanduser()
    data: dict = {}
    if path.is_file():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError(f"config must be a JSON object: {path}")
        data = loaded
    elif explicit:
        raise FileNotFoundError(f"config file not found: {path}")

    def _flt(key: str) -> float | None:
        return float(data[key]) if data.get(key) not in (None, "") else None

    state_root = pathlib.Path(
        os.environ.get("XDG_STATE_HOME") or pathlib.Path.home() / ".local/state"
    )
    state_dir = pathlib.Path(data.get("stateDir") or state_root / "cptn-fleet").expanduser()
    raw_hosts = data.get("hosts")
    hosts = (
        tuple(_parse_host(h) for h in raw_hosts)
        if isinstance(raw_hosts, list) and raw_hosts
        else (Host("local"),)
    )
    daily = (
        DEFAULT_GOOGLE_DAILY_USD
        if _flt("googleDailyUsd") is None
        else float(_flt("googleDailyUsd"))
    )
    start, stop = google_thresholds(daily, _flt("googleStartUsd"), _flt("googleStopUsd"))
    hs, he = _flt("googleHostStartUsd"), _flt("googleHostStopUsd")
    limits = Limits(
        google_daily_usd=daily,
        google_start_usd=start,
        google_stop_usd=stop,
        google_host_start_usd=DEFAULT_GOOGLE_HOST_START_USD if hs is None else hs,
        google_host_stop_usd=DEFAULT_GOOGLE_HOST_STOP_USD if he is None else he,
        google_rpd=int(float(data.get("googleRpd") or DEFAULT_GOOGLE_RPD)),
        google_models=tuple(data.get("googleModels") or DEFAULT_GOOGLE_MODELS),
    )
    return Config(
        hosts=hosts,
        inbox_host=str(data.get("inboxHost") or ""),
        inbox_env_id=str(data.get("inboxEnvId") or ""),
        inbox_providers=tuple(str(p) for p in data.get("inboxProviders") or ()),
        inbox_prefixes=tuple(str(p) for p in data.get("inboxPrefixes") or ()),
        inbox_state_path=pathlib.Path(
            data.get("inboxStatePath") or state_dir / "inbox-state.json"
        ).expanduser(),
        state_dir=state_dir,
        exclude_thread_ids=tuple(str(t) for t in data.get("excludeThreadIds") or ()),
        google_sessions_dir=pathlib.Path(
            data.get("googleSessionsDir") or "~/.pi/agent/sessions"
        ).expanduser(),
        google_auth_path=pathlib.Path(
            data.get("googleAuthPath") or "~/.pi/agent/auth.json"
        ).expanduser(),
        limits=limits,
        queue_path=(
            pathlib.Path(data["queuePath"]).expanduser() if data.get("queuePath") else None
        ),
        output_md_path=pathlib.Path(
            data.get("outputMdPath") or state_dir / "fleet-status.md"
        ).expanduser(),
        cache_path=pathlib.Path(
            data.get("cachePath") or state_dir / "fleet-monitor-last.json"
        ).expanduser(),
        timezone=str(data.get("timezone") or "UTC"),
        repo_owner=str(data.get("repoOwner") or "").strip(),
        tracked_items=tuple(r for r in data.get("trackedItems") or () if isinstance(r, dict)),
        extra_links=tuple(r for r in data.get("extraLinks") or () if isinstance(r, dict)),
    )
