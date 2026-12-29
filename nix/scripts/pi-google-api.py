#!/usr/bin/env python3
"""Run Pi with an isolated config dir exposing only the google provider."""

import json
import os
import shutil
import stat
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

DEFAULT_SETTINGS = {
    "collapseChangelog": True,
    "defaultModel": "gemini-4-neon",
    "defaultProvider": "google",
    "defaultThinkingLevel": "high",
    "enabledModels": [
        "google/gemini-4-neon:high",
        "google/gemini-helium:high",
    ],
    "hideThinkingBlock": True,
    "packages": [],
    "quietStartup": True,
    "theme": "dark",
}


def warn(msg: str) -> None:
    print(f"pi-google-api: {msg}", file=sys.stderr)


def dump(data: dict) -> str:
    return json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def read_obj(path: Path) -> tuple[bool, dict | None]:
    """Return (exists, parsed_dict). Missing files return (False, None)."""
    if not os.path.lexists(path):
        return False, None
    if not path.is_file():
        return True, None
    try:
        data = json.loads(
            path.read_text("utf-8"),
            parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)),
        )
    except (OSError, ValueError):
        return True, None
    return True, data if isinstance(data, dict) else None


def write_if_changed(target: Path, data: dict, mode: int = 0o600) -> None:
    if target.is_symlink() or (os.path.lexists(target) and not target.is_file()):
        warn(f"refusing to replace non-regular path: {target}")
        return
    desired = dump(data)
    if target.is_file():
        try:
            current = target.read_text("utf-8")
            cur_mode = stat.S_IMODE(target.stat().st_mode)
        except OSError:
            current, cur_mode = None, None
        if current == desired:
            if cur_mode != mode:
                target.chmod(mode)
            return
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            os.fchmod(fh.fileno(), mode)
            fh.write(desired)
        if target.is_symlink() or (os.path.lexists(target) and not target.is_file()):
            warn(f"refusing to replace non-regular path: {target}")
            return
        os.replace(tmp, target)
    finally:
        with suppress(OSError):
            os.unlink(tmp)


def checked_at(store: dict | None) -> int:
    google = store.get("google") if isinstance(store, dict) else None
    ts = google.get("checkedAt") if isinstance(google, dict) else None
    return ts if type(ts) is int else -1


def sync_isolated_dir(src: Path, dst: Path) -> bool:
    if dst.is_symlink() or (os.path.lexists(dst) and not dst.is_dir()):
        warn(f"refusing to use non-directory agent dir: {dst}")
        return False
    dst.mkdir(parents=True, exist_ok=True, mode=0o700)
    if stat.S_IMODE(dst.stat().st_mode) != 0o700:
        dst.chmod(0o700)

    auth_exists, src_auth = read_obj(src / "auth.json")
    if auth_exists and src_auth is None:
        warn(f"invalid JSON object in {src / 'auth.json'}; leaving auth.json untouched")
    else:
        google_auth = {"google": src_auth["google"]} if src_auth and "google" in src_auth else {}
        write_if_changed(dst / "auth.json", google_auth)

    models_exists, src_models = read_obj(src / "models.json")
    if models_exists and src_models is None:
        warn(f"invalid JSON object in {src / 'models.json'}; leaving models.json untouched")
    else:
        providers = src_models.get("providers") if src_models else None
        google_models = (
            {"providers": {"google": providers["google"]}}
            if isinstance(providers, dict) and "google" in providers
            else {}
        )
        write_if_changed(dst / "models.json", google_models)

    write_if_changed(dst / "settings.json", DEFAULT_SETTINGS)

    store_exists, src_store = read_obj(src / "models-store.json")
    _, dst_store = read_obj(dst / "models-store.json")
    if (
        dst_store is not None
        and "google" in dst_store
        and checked_at(dst_store) >= checked_at(src_store)
    ):
        if set(dst_store) != {"google"}:
            write_if_changed(dst / "models-store.json", {"google": dst_store["google"]})
    elif store_exists and src_store is not None and "google" in src_store:
        write_if_changed(dst / "models-store.json", {"google": src_store["google"]})
    elif dst_store is not None and set(dst_store) - {"google"}:
        write_if_changed(dst / "models-store.json", {})

    return True


def main(argv: list[str]) -> int:
    home = Path.home()
    src = home / ".pi/agent"
    dst = home / ".pi/agent-google-api"
    if not sync_isolated_dir(src, dst):
        return 1
    pi_bin = shutil.which("pi")
    if not pi_bin:
        warn("pi CLI not found on PATH")
        return 127
    # shortcut: ambient provider env vars (e.g. OPENAI_API_KEY) are not stripped;
    # strip them here if T3 Code ever inherits them for this instance.
    os.environ["PI_CODING_AGENT_DIR"] = str(dst)
    os.execv(pi_bin, [pi_bin, *argv])
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except OSError as exc:
        warn(str(exc))
        sys.exit(1)
