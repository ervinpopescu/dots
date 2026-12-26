#!/usr/bin/env python3
"""Measure how fast Zsh and Neovim start from a built Home Manager tree.

Every run uses a throwaway HOME below tmp/, so the live home is never read by
the shell or the editor under test.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import pty
import re
import resource
import select
import shutil
import signal
import statistics
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ROWS, COLS = 50, 160
PROMPT = "└─".encode()
CSI_U = b"\x1b[?u"

# What a terminal answers to the queries that Neovim sends at startup. Without
# the answers Neovim waits for timeouts that no real terminal causes.
REPLIES = [
    (re.compile(rb"\x1b\[c|\x1b\[0c"), b"\x1b[?62;22c"),
    (re.compile(rb"\x1b\[6n"), b"\x1b[1;1R"),
    (re.compile(rb"\x1b\[5n"), b"\x1b[0n"),
    (re.compile(rb"\x1b\[\?u"), b"\x1b[?0u"),
    (re.compile(rb"\x1b\]11;\?(?:\x07|\x1b\\)"), b"\x1b]11;rgb:1e1e/1e1e/2e2e\x1b\\"),
]


def clone(src: Path, dst: Path) -> None:
    """Copy a tree; use a copy-on-write clone where the file system has one."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    flag = "-Rc" if sys.platform == "darwin" else "-a"
    extra = [] if sys.platform == "darwin" else ["--reflink=auto"]
    subprocess.run(["cp", flag, *extra, f"{src}/", str(dst)], check=True)


def link_tree(src: Path, dst: Path) -> None:
    """Mirror Home Manager's activation: real directories, symlinked files."""
    for root, dirs, files in os.walk(src):
        target = dst / Path(root).relative_to(src)
        target.mkdir(parents=True, exist_ok=True)
        for name in [d for d in dirs if os.path.islink(os.path.join(root, d))]:
            (target / name).symlink_to(os.path.realpath(os.path.join(root, name)))
        for name in files:
            (target / name).symlink_to(os.path.realpath(os.path.join(root, name)))


def bench_home(name: str) -> Path:
    """Accept a plain name only: make_home deletes this folder."""
    repo = REPO.resolve()
    tmp_dir = repo / "tmp"
    bench = tmp_dir / "bench"
    if tmp_dir.is_symlink() or bench.is_symlink():
        raise SystemExit(f"refusing symlinked bench root: {bench}")
    home = bench / name
    if (
        Path(name).name != name
        or name in ("", ".", "..")
        or home.is_symlink()
        or bench.resolve() != repo / "tmp" / "bench"
        or home.resolve() != bench.resolve() / name
    ):
        raise SystemExit(f"--name must be a plain folder name in {bench}: {name!r}")
    return home


def replace_file(home: Path, path: Path, data: bytes) -> None:
    """Write a new file in the temporary home; never write through a link."""
    if not path.parent.resolve().is_relative_to(home.resolve()):
        raise SystemExit(f"{path.parent} leaves the temporary home")
    path.unlink(missing_ok=True)
    path.write_bytes(data)


def make_home(args: argparse.Namespace, name: str) -> Path:
    home = bench_home(name)
    if home.exists():
        subprocess.run(["chmod", "-R", "u+w", str(home)], check=False)
        shutil.rmtree(home)
    home.mkdir(parents=True)
    link_tree(Path(args.home_files).resolve(), home)
    (home / "tmp").mkdir()
    state = home / ".local/state/zsh"
    state.mkdir(parents=True, exist_ok=True)
    now = int(time.time())
    history = "".join(
        f": {now - 5000 + i}:0;git show commit-{i} -- src/file-{i}.c\n" for i in range(5000)
    )
    replace_file(home, state / "history", history.encode())
    data = home / ".local/share"
    replace_file(home, data / "z", f"{home}|10|{now}\n".encode())
    for path in args.seed or []:
        source = Path(path).expanduser().resolve()
        rel = source.relative_to(Path.home())
        if (home / rel).is_symlink() or (home / rel).exists():
            continue
        clone(source, home / rel)
    if args.zplug and not (data / "zplug").exists():
        # Only the plugin checkouts: zplug builds its own caches in this HOME.
        clone(Path.home() / ".local/share/zplug/repos", data / "zplug/repos")
    if args.etc_zshrc:
        # /etc/zshrc is a fixed path. Skip the live one (NOSYSZSHRC) and source
        # the built one at the same point of the start sequence.
        rc = home / ".config/zsh/.zshrc"
        real = os.readlink(rc)
        rc.unlink()
        rc.write_text(
            f"unset NOSYSZSHRC\nsource {Path(args.etc_zshrc).resolve()}\nsource {real}\n"
        )
    return home


def base_env(args: argparse.Namespace, home: Path) -> dict[str, str]:
    env = {
        "HOME": str(home),
        "USER": os.environ["USER"],
        "LOGNAME": os.environ["USER"],
        "SHELL": args.zsh,
        "TERM": "xterm-256color",
        "COLORTERM": "truecolor",
        "LANG": "en_US.UTF-8",
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "TMPDIR": str(home / "tmp"),
    }
    if args.etc_zshrc:
        env["NOSYSZSHRC"] = "1"
    return env


class Session:
    """One program on a pseudo terminal, with a time stamp for each output."""

    def __init__(self, argv: list[str], env: dict[str, str], cwd: Path):
        self.out = b""
        self.answered = 0
        self.start = time.perf_counter()
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.chdir(cwd)
            os.execve(argv[0], argv, env)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))

    def send(self, data: bytes) -> None:
        os.write(self.fd, data)

    def pump(self, timeout: float) -> bool:
        if not select.select([self.fd], [], [], timeout)[0]:
            return True
        try:
            chunk = os.read(self.fd, 65536)
        except OSError:
            return False
        if not chunk:
            return False
        self.out += chunk
        tail = self.out[self.answered :]
        end = 0
        for query, reply in REPLIES:
            for match in query.finditer(tail):
                self.send(reply)
                end = max(end, match.end())
        self.answered += end
        return True

    def until(self, needle: bytes, timeout: float = 30) -> float:
        """Return milliseconds from the start until `needle` was printed."""
        deadline = time.perf_counter() + timeout
        while needle not in self.out:
            if time.perf_counter() > deadline or not self.pump(0.5):
                raise RuntimeError(f"{needle!r} not seen; last output: {self.out[-600:]!r}")
        return (time.perf_counter() - self.start) * 1000

    def quiet(self, seconds: float) -> None:
        """Read until nothing was printed for `seconds`."""
        while True:
            size = len(self.out)
            end = time.perf_counter() + seconds
            while time.perf_counter() < end:
                if not self.pump(0.02):
                    return
            if len(self.out) == size:
                return

    def close(self) -> None:
        try:
            os.killpg(self.pid, signal.SIGHUP)
        except (ProcessLookupError, PermissionError):
            pass
        os.close(self.fd)
        for _ in range(100):
            if os.waitpid(self.pid, os.WNOHANG)[0]:
                return
            time.sleep(0.01)
        os.kill(self.pid, signal.SIGKILL)
        os.waitpid(self.pid, 0)


def reset_caches(home: Path) -> None:
    """Return the home to the state right after activation."""
    for rel in (".cache", ".local/share/zplug/cache", ".local/state/nvim"):
        shutil.rmtree(home / rel, ignore_errors=True)
    for dump in (home / ".local/share/zplug").glob("zcompdump*"):
        dump.unlink()


def start(
    args: argparse.Namespace, home: Path, argv: list[str], env: dict[str, str], cwd: Path
) -> Session:
    if args.cold:
        reset_caches(home)
    return Session(argv, env, cwd)


def zsh_run(args: argparse.Namespace, home: Path, cwd: Path) -> dict[str, float]:
    argv = [args.zsh, "-l", "-i"]
    env = base_env(args, home)
    result = {}

    shell = start(args, home, argv, env, cwd)
    result["prompt_ms"] = shell.until(PROMPT)
    shell.quiet(0.4)
    shell.close()

    # Typed before the shell exists: must run as soon as the shell is ready.
    shell = start(args, home, argv, env, cwd)
    shell.send(b"print -r -- RE''ADY-$((6*7))\r")
    result["command_ms"] = shell.until(b"READY-42")
    shell.quiet(0.4)
    shell.close()

    # Typed one key at a time while the shell starts.
    shell = start(args, home, argv, env, cwd)
    word = "abcdefghijklmnopqrstuvwxyz0123456789" * 2
    for char in f"print -r -- k''eys:{word}\r":
        shell.send(char.encode())
        shell.pump(0)
        time.sleep(0.004)
    try:
        shell.until(f"keys:{word}".encode(), 10)
        result["keys_lost"] = 0
    except RuntimeError:
        result["keys_lost"] = 1
    shell.quiet(0.2)
    shell.close()
    return result


def nvim_env(args: argparse.Namespace, home: Path) -> dict[str, str]:
    """Start Neovim with the environment that the shell under test exports."""
    env = base_env(args, home)
    raw = subprocess.run(
        [args.zsh, "-c", "env -0"], env=env, capture_output=True, check=True, cwd=home
    ).stdout
    return dict(item.split("=", 1) for item in raw.decode().split("\0") if "=" in item)


def clear_swaps(home: Path) -> None:
    swap_dir = home / ".local/state/nvim/swap"
    if swap_dir.exists():
        for swp in swap_dir.iterdir():
            swp.unlink(missing_ok=True)


def nvim_run(args: argparse.Namespace, home: Path, cwd: Path, source: Path) -> dict[str, float]:
    env = nvim_env(args, home)
    nvim = args.nvim or shutil.which("nvim", path=env["PATH"])
    argv = [nvim, str(source)]
    first_word = args.needle.encode()
    result = {}

    clear_swaps(home)
    editor = start(args, home, argv, env, cwd)
    result["text_ms"] = editor.until(first_word)
    editor.quiet(1.0)
    editor.close()

    # Typed before the editor exists: an Ex command that prints a marker.
    clear_swaps(home)
    editor = start(args, home, argv, env, cwd)
    editor.send(b':call chansend(v:stderr, "<"."READY>")\r')
    result["input_ms"] = editor.until(b"<READY>")
    editor.quiet(1.0)
    editor.close()

    # Typed one key at a time into the buffer while the editor starts.
    word = "abcdefghijklmnopqrstuvwxyz0123456789" * 2
    clear_swaps(home)
    editor = start(args, home, argv, env, cwd)
    for char in f"ggO{word}\x1b":
        editor.send(char.encode())
        editor.pump(0)
        time.sleep(0.004)
    editor.quiet(1.0)
    probe = home / "tmp" / "line"
    probe.unlink(missing_ok=True)
    # The first Esc may only close a completion popup.
    editor.send(b"\x1b")
    editor.quiet(0.3)
    editor.send(f":call writefile(getline(1,1), '{probe}')\r".encode())
    editor.quiet(0.5)
    line = probe.read_text().strip() if probe.exists() else ""
    result["keys_lost"] = 0 if line.endswith(word) else 1
    editor.send(b":qa!\r")
    editor.quiet(0.3)
    editor.close()
    return result


def cpu(func, *params) -> tuple[dict[str, float], float]:
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    result = func(*params)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    used = after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
    return result, used * 1000


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool", choices=["zsh", "nvim", "home"])
    parser.add_argument("--home-files", required=True, help="built Home Manager home-files")
    parser.add_argument("--name", default="run", help="name of the temporary home")
    parser.add_argument("--runs", type=int, default=15)
    parser.add_argument("--cold", action="store_true", help="delete all caches before each run")
    parser.add_argument("--keep", action="store_true", help="reuse the temporary home")
    parser.add_argument("--zplug", action="store_true", help="copy the installed zplug plugins")
    parser.add_argument("--seed", action="append", help="also copy this directory below ~")
    parser.add_argument("--etc-zshrc", help="built /etc/zshrc to use instead of the live one")
    parser.add_argument("--zsh", default="/bin/zsh")
    parser.add_argument("--nvim")
    parser.add_argument("--cwd", type=Path)
    parser.add_argument("--file", type=Path, default=Path(__file__).resolve())
    parser.add_argument(
        "--needle", default="throwaway", help="text on the first screen of --file"
    )
    args = parser.parse_args()

    home = bench_home(args.name)
    if not args.keep or not home.exists():
        home = make_home(args, args.name)
    if args.tool == "home":
        print(home)
        return
    cwd = args.cwd or home
    source = home / "tmp" / args.file.name
    replace_file(home, source, args.file.read_bytes())

    run = (
        (lambda: zsh_run(args, home, cwd))
        if args.tool == "zsh"
        else (lambda: nvim_run(args, home, cwd, source))
    )
    if not args.cold:
        run()
        run()
    rows = []
    for _ in range(args.runs):
        row, used = cpu(run)
        row["cpu_ms"] = used / 3
        rows.append(row)
    summary = {
        key: {
            "median": round(statistics.median(r[key] for r in rows), 1),
            "min": round(min(r[key] for r in rows), 1),
            "max": round(max(r[key] for r in rows), 1),
        }
        for key in rows[0]
    }
    print(json.dumps({"tool": args.tool, "cold": args.cold, "runs": args.runs, **summary}))


if __name__ == "__main__":
    main()
