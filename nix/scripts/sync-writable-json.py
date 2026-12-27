#!/usr/bin/env python3
"""Sync Nix JSON defaults into writable settings files."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path

USAGE = (
    "usage: sync-writable-json [--dry-run] [--seed-only] [--seed-missing] "
    "[--merge] [--fill] [--preserve KEY]... TARGET_FILE DEFAULTS_JSON_FILE"
)
_SKIP = r"^(/[^ \t]*/)?(sh|bash|zsh|grep|egrep|fgrep|rg|awk|sed|python[0-9.]*)[ \t]"
_T3_RE = re.compile(
    r"^/.*/T3 Code[^/]*\.app/Contents/MacOS/T3 Code|^([^ \t=]*/)?t3([ \t]|$)|"
    r"^([^ \t=]*/)?node([ \t]+-[^ \t]+)*[ \t]+([^ \t=]*/)?node_modules/\.bin/t3([ \t]|$)|"
    r"^([^ \t=]*/)?t3-?code([ \t]|$)|(^|[ \t])/[^= \t]*/apps/server/dist/bin\.mjs([ \t]|$)"
)


def warn(msg: str, rc: int = 0) -> int:
    print(f"sync-writable-json: {msg}", file=sys.stderr)
    return rc


def dump(data: dict) -> str:
    return json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def read_obj(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(
            path.read_text("utf-8"),
            parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)),
        )
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_atomic(target: Path, tag: str, data: dict, seed=False, guard=False) -> int:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.{tag}", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            os.fchmod(fh.fileno(), 0o600)
            fh.write(dump(data))
        if seed:
            try:
                os.link(tmp, target, follow_symlinks=False)
                return 0
            except OSError:
                if os.path.lexists(target):
                    return warn(f"target appeared concurrently; leaving it untouched: {target}")
                return warn(f"failed to seed file: {target}", 1)
        if guard and (target.is_symlink() or target.is_dir()):
            return warn(f"refusing to replace non-regular path: {target}")
        os.replace(tmp, target)
        return 0
    finally:
        with suppress(OSError):
            os.unlink(tmp)


def _ps(ps: str, *args: str) -> str | None:
    try:
        r = subprocess.run(
            [ps, *args], capture_output=True, text=True, errors="replace", check=False
        )
    except (OSError, ValueError):
        return None
    return r.stdout if r.returncode == 0 else None


def _alive(pid: int) -> bool:
    with suppress(OSError, OverflowError):
        os.kill(pid, 0)
        return True
    return False


def t3_running(tdir: Path) -> bool:
    ps = shutil.which("ps") or ("/bin/ps" if os.access("/bin/ps", os.X_OK) else None)
    if not ps:
        return bool(warn("ps unavailable; assuming T3 Code may be running", 1))
    rt = read_obj(tdir / "server-runtime.json")
    pid = rt.get("pid") if rt else None
    if type(pid) in (int, float) and pid > 0 and pid == int(pid) and _alive(pid := int(pid)):
        out = _ps(ps, "-p", str(pid), "-o", "args=")
        if out is None and _alive(pid):
            return bool(
                warn(
                    f"unable to verify server-runtime.json PID {pid}; assuming T3 Code may be running",
                    1,
                )
            )
        if out and any(_T3_RE.search(ln) for ln in out.splitlines() if not re.search(_SKIP, ln)):
            return True
    out = _ps(ps, "-axo", "args=")
    if out is None:
        return bool(warn("process check failed; assuming T3 Code may be running", 1))
    return any(_T3_RE.search(ln) for ln in out.splitlines() if not re.search(_SKIP, ln))


def merge_file(target: Path, defaults: dict) -> int:
    target.parent.mkdir(parents=True, exist_ok=True)
    # Same mkdir lock as Pi's proper-lockfile (<realpath>.lock).
    lock = Path(f"{target.resolve() if target.exists() else target.parent / target.name}.lock")
    for _ in range(300):
        try:
            lock.mkdir()
            break
        except FileExistsError:
            time.sleep(0.1)
    else:
        return warn("auth file is locked; leaving it untouched")
    try:
        is_file = target.is_file()
        cur = read_obj(target) if is_file else None
        if is_file and cur is None:
            return warn("refusing to merge into non-object JSON")
        desired = {**cur, **defaults} if cur is not None else defaults
        if not target.is_symlink() and cur is not None and dump(cur) == dump(desired):
            target.chmod(0o600)
            return 0
        if target.is_dir():
            return warn("refusing to replace directory destination")
        return write_atomic(target, "merge.", desired)
    finally:
        with suppress(OSError):
            lock.rmdir()


def main(argv: list[str]) -> int:
    flags = {k: False for k in ("dry-run", "seed-only", "seed-missing", "merge", "fill")}
    preserve, i = [], 0
    while i < len(argv) and argv[i].startswith("-"):
        arg, i = argv[i], i + 1
        if arg == "--":
            break
        if arg.startswith("--") and arg[2:] in flags:
            flags[arg[2:]] = True
        elif arg == "--preserve" and i < len(argv):
            preserve.append(argv[i])
            i += 1
        else:
            return print(USAGE, file=sys.stderr) or 2
    if len(argv) - i != 2:
        return print(USAGE, file=sys.stderr) or 2
    target, defaults_path = Path(argv[i]), Path(argv[i + 1])
    if not defaults_path.is_file():
        return warn(f"defaults file not found: {defaults_path}", 1)
    if (defaults := read_obj(defaults_path)) is None:
        return warn(f"invalid defaults JSON object: {defaults_path}", 1)
    is_link, exists, is_file = target.is_symlink(), os.path.lexists(target), target.is_file()
    if flags["seed-missing"] or flags["fill"]:
        verb = "seed" if flags["seed-missing"] else "fill"
        if is_link:
            return warn(f"refusing to {verb} symlink: {target}")
        if exists and not is_file:
            return warn(f"refusing to {verb} non-regular path: {target}")
        if flags["seed-missing"] and is_file:
            return 0
        if flags["dry-run"]:
            return print(f"Would sync writable JSON settings at {target}") or 0
        if not exists:
            return write_atomic(target, "fill.", defaults, seed=True)
        if t3_running(target.parent):
            return warn(f"T3 Code is running; skipping fill of existing file: {target}")
        if (cur := read_obj(target)) is None:
            return warn(f"refusing to fill non-object JSON: {target}")
        desired = {**defaults, **cur}
        if dump(cur) == dump(desired):
            return 0
        return write_atomic(target, "fill.", desired, guard=True)
    if flags["merge"] and exists and not is_file:
        return warn("refusing to merge into non-regular path")
    if not is_link and exists and not is_file:
        return warn(f"refusing to modify non-regular path: {target}")
    if flags["merge"]:
        return (
            print(f"Would sync writable JSON settings at {target}") or 0
            if flags["dry-run"]
            else merge_file(target, defaults)
        )
    if flags["seed-only"] and not is_link and is_file:
        return 0
    cur = read_obj(target) if is_file else None
    kept = {k: cur[k] for k in preserve if k in cur} if not flags["seed-only"] and cur else {}
    desired = cur if flags["seed-only"] and cur is not None else {**defaults, **kept}
    if not is_link and cur is not None and dump(cur) == dump(desired):
        return 0
    if flags["dry-run"]:
        return print(f"Would sync writable JSON settings at {target}") or 0
    return write_atomic(target, "", desired)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except OSError as exc:
        sys.exit(warn(str(exc), 1))
