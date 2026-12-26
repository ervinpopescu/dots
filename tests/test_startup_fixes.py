"""Regression tests for the shell and editor startup changes."""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_nix_migration import render_template

REPO_ROOT = Path(__file__).resolve().parent.parent
ZSH_NIX = (REPO_ROOT / "nix/home/profiles/zsh.nix").read_text()
ZSH = shutil.which("zsh")
needs_zsh = pytest.mark.skipif(ZSH is None, reason="zsh not installed")

spec = importlib.util.spec_from_file_location("startup", REPO_ROOT / "tests/bench/startup.py")
startup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(startup)


def zsh(script: str, home: Path) -> str:
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    return subprocess.run(
        [ZSH, "-f", "-c", script], env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


def completions_rc(tmp_path: Path) -> Path:
    conditions = {
        'eq .chezmoi.os "darwin"': True,
        ".is_cloudtop": False,
        ".is_linux": False,
        "not .is_cloudtop": True,
    }
    path = tmp_path / "completions.zsh"
    template = (REPO_ROOT / "dot_config/zsh/rc/completions.zsh.tmpl").read_text()
    path.write_text(render_template(template, conditions=conditions))
    return path


def completion(folder: Path, command: str, function: str | None = None) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / (function or f"_{command}")).write_text(f"#compdef {command}\n")


def load(tmp_path: Path, folders: list[Path], command: str, before: str = "") -> str:
    fpath = " ".join(f"'{f}'" for f in folders)
    return zsh(
        f"fpath=({fpath} $fpath); {before}\n"
        f"source '{completions_rc(tmp_path)}' >/dev/null\n"
        f"print -r -- ${{_comps[{command}]}}",
        tmp_path,
    )


def test_bench_name_cannot_leave_the_bench_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(startup, "REPO", tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "tmp/bench").mkdir(parents=True)
    (tmp_path / "tmp/bench/link").symlink_to(outside)
    for name in (str(outside), "../../outside", "..", ".", "", "a/b", "link"):
        with pytest.raises(SystemExit):
            startup.make_home(argparse.Namespace(), name)
    assert outside.is_dir()


def test_bench_rejects_symlinked_tmp_or_bench_root(tmp_path, monkeypatch):
    outside_tmp = tmp_path / "outside_tmp"
    (outside_tmp / "bench/run").mkdir(parents=True)
    repo_a = tmp_path / "repo_a"
    repo_a.mkdir()
    (repo_a / "tmp").symlink_to(outside_tmp)
    monkeypatch.setattr(startup, "REPO", repo_a)
    with pytest.raises(SystemExit):
        startup.make_home(argparse.Namespace(), "run")
    assert (outside_tmp / "bench/run").is_dir()

    outside_bench = tmp_path / "outside_bench"
    (outside_bench / "run").mkdir(parents=True)
    repo_b = tmp_path / "repo_b"
    (repo_b / "tmp").mkdir(parents=True)
    (repo_b / "tmp/bench").symlink_to(outside_bench)
    monkeypatch.setattr(startup, "REPO", repo_b)
    with pytest.raises(SystemExit):
        startup.make_home(argparse.Namespace(), "run")
    assert (outside_bench / "run").is_dir()


def test_bench_history_link_is_not_written_through(tmp_path, monkeypatch):
    monkeypatch.setattr(startup, "REPO", tmp_path)
    real = tmp_path / "files/.local/state/zsh/history"
    real.parent.mkdir(parents=True)
    real.write_text("keep me\n")
    (tmp_path / "files/.local/share").mkdir()
    args = argparse.Namespace(
        home_files=str(tmp_path / "files"), seed=None, zplug=False, etc_zshrc=None
    )
    home = startup.make_home(args, "run")
    assert real.read_text() == "keep me\n"
    assert not (home / ".local/state/zsh/history").is_symlink()


@needs_zsh
def test_writable_completion_folder_is_ignored_even_after_an_old_dump(tmp_path):
    unsafe = tmp_path / "unsafe"
    completion(unsafe, "evilcmd")
    unsafe.chmod(0o777)
    dump = tmp_path / ".cache/zcompdump"
    dump.parent.mkdir()
    zsh(f"fpath=('{unsafe}' $fpath); autoload -Uz compinit; compinit -u -d '{dump}'", tmp_path)
    assert load(tmp_path, [unsafe], "evilcmd") == ""
    # Poisoning the exact hashed dump file with compinit -u must also be rejected.
    hashed = [p for p in (tmp_path / ".cache").glob("zcompdump-*") if p.is_file()]
    assert len(hashed) == 1
    hashed[0].unlink()
    zsh(
        f"fpath=('{unsafe}' $fpath); autoload -Uz compinit; compinit -u -d '{hashed[0]}'",
        tmp_path,
    )
    assert load(tmp_path, [unsafe], "evilcmd") == ""


@needs_zsh
def test_cache_refresh_never_truncates_symlinked_dump_or_key(tmp_path):
    cache = tmp_path / ".cache"
    cache.mkdir()
    victim_key = tmp_path / "victim_key"
    victim_key.write_text("keep key\n")
    (cache / "zcompdump.key").symlink_to(victim_key)

    load(tmp_path, [], "ls")
    assert victim_key.read_text() == "keep key\n"

    dumps = [p for p in cache.glob("zcompdump*") if p.name != "zcompdump.key"]
    assert len(dumps) == 1
    dump_path = dumps[0]
    victim_dump = tmp_path / "victim_dump"
    victim_dump.write_text("keep dump\n")
    dump_path.unlink()
    dump_path.symlink_to(victim_dump)

    load(tmp_path, [], "ls")
    assert victim_dump.read_text() == "keep dump\n"
    assert not dump_path.is_symlink()
    assert dump_path.is_file()


@needs_zsh
def test_directory_symlink_at_dump_path_is_replaced(tmp_path):
    load(tmp_path, [], "ls")
    dumps = list((tmp_path / ".cache").glob("zcompdump-*"))
    assert len(dumps) == 1
    dump_path = dumps[0]
    target_dir = tmp_path / "target_dir"
    target_dir.mkdir()
    dump_path.unlink()
    dump_path.symlink_to(target_dir)

    load(tmp_path, [], "ls")
    assert list(target_dir.iterdir()) == []
    assert not dump_path.is_symlink()
    assert dump_path.is_file()
    mtime_after = dump_path.stat().st_mtime_ns

    # Warm run reuses the replaced regular file and leaves target_dir empty.
    load(tmp_path, [], "ls")
    assert list(target_dir.iterdir()) == []
    assert dump_path.stat().st_mtime_ns == mtime_after


@needs_zsh
def test_dump_fallback_does_not_write_through_symlink_when_unlink_fails(tmp_path):
    load(tmp_path, [], "ls")
    (dump_path,) = (tmp_path / ".cache").glob("zcompdump-*")
    target_dir = tmp_path / "target_dir"
    target_dir.mkdir()
    dump_path.unlink()
    dump_path.symlink_to(target_dir)

    # An mv without -T, and an rm that cannot remove the dump symlink.
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    real = {name: shutil.which(name) for name in ("mv", "rm")}
    (stubs / "mv").write_text(f'#!/bin/sh\n[ "$1" = -fT ] && exit 1\nexec {real["mv"]} "$@"\n')
    (stubs / "rm").write_text(
        "#!/bin/sh\n"
        f'for a in "$@"; do [ "$a" = "{dump_path}" ] && exit 1; done\n'
        f'exec {real["rm"]} "$@"\n'
    )
    for stub in stubs.iterdir():
        stub.chmod(0o755)

    before = f"OSTYPE=linux-gnu; path=('{stubs}' $path)"
    assert load(tmp_path, [], "ls", before) != ""
    assert dump_path.is_symlink()
    assert list(target_dir.iterdir()) == []


@needs_zsh
def test_warm_startup_removes_writable_dir_from_fpath(tmp_path):
    unsafe = tmp_path / "unsafe"
    safe = tmp_path / "safe"
    completion(unsafe, "evilcmd")
    (unsafe / "_shadow").write_text("#compdef shadow\nprint -r -- from_unsafe\n")
    unsafe.chmod(0o777)
    safe.mkdir()
    (safe / "_shadow").write_text("#compdef shadow\nprint -r -- from_safe\n")

    rc = completions_rc(tmp_path)
    probe = (
        f"fpath=('{unsafe}' '{safe}' $fpath)\n"
        f"source '{rc}' >/dev/null\n"
        f'print -r -- "in_unsafe=$(( fpath[(Ie){unsafe}] > 0 ))"\n'
        f'print -r -- "in_safe=$(( fpath[(Ie){safe}] > 0 ))"\n'
        f'print -r -- "evil=${{_comps[evilcmd]}}"\n'
        f'print -r -- "shadow=${{_comps[shadow]}}"\n'
        f"autoload -Uz _shadow\n"
        f"if (( $+_comps[shadow] )); then _shadow; fi\n"
    )
    # Cold startup builds the dump and strips unsafe from fpath.
    cold_out = zsh(probe, tmp_path).splitlines()
    assert cold_out == ["in_unsafe=0", "in_safe=1", "evil=", "shadow=_shadow", "from_safe"]
    dumps = list((tmp_path / ".cache").glob("zcompdump-*"))
    assert len(dumps) == 1
    mtime_before = dumps[0].stat().st_mtime_ns

    # Warm startup reuses the dump and must still drop unsafe from fpath.
    warm_out = zsh(probe, tmp_path).splitlines()
    assert warm_out == ["in_unsafe=0", "in_safe=1", "evil=", "shadow=_shadow", "from_safe"]
    assert dumps[0].stat().st_mtime_ns == mtime_before

    # Making safe writable later must invalidate the cache and drop safe too.
    safe.chmod(0o777)
    after_chmod = zsh(probe, tmp_path).splitlines()
    assert after_chmod == ["in_unsafe=0", "in_safe=0", "evil=", "shadow="]


@needs_zsh
def test_different_fpath_shells_use_separate_dumps(tmp_path):
    dir_a = tmp_path / "dir_a"
    dir_b = tmp_path / "dir_b"
    completion(dir_a, "cmda")
    completion(dir_b, "cmdb")

    assert load(tmp_path, [dir_a], "cmda") == "_cmda"
    assert load(tmp_path, [dir_b], "cmdb") == "_cmdb"

    dumps = sorted((tmp_path / ".cache").glob("zcompdump-*"))
    assert len(dumps) == 2
    mtimes = [p.stat().st_mtime_ns for p in dumps]

    assert load(tmp_path, [dir_a], "cmda") == "_cmda"
    assert load(tmp_path, [dir_a], "cmdb") == ""
    assert load(tmp_path, [dir_b], "cmdb") == "_cmdb"
    assert load(tmp_path, [dir_b], "cmda") == ""
    assert [p.stat().st_mtime_ns for p in dumps] == mtimes


@needs_zsh
def test_inplace_compdef_edit_rebuilds_dump(tmp_path):
    comp_dir = tmp_path / "comps"
    comp_dir.mkdir()
    comp_file = comp_dir / "_mytool"
    comp_file.write_text("#compdef oldcmd\n")

    assert load(tmp_path, [comp_dir], "oldcmd") == "_mytool"
    # Overwrite in place with the same byte length so dir mtime does not change.
    dir_mtime = comp_dir.stat().st_mtime_ns
    comp_file.write_text("#compdef newcmd\n")
    assert comp_dir.stat().st_mtime_ns == dir_mtime

    assert load(tmp_path, [comp_dir], "newcmd") == "_mytool"
    assert load(tmp_path, [comp_dir], "oldcmd") == ""


@needs_zsh
def test_inplace_compdef_edit_with_future_sibling_rebuilds_dump(tmp_path):
    import time

    comp_dir = tmp_path / "comps"
    comp_dir.mkdir()
    comp_file = comp_dir / "_mytool"
    comp_file.write_text("#compdef oldcmd\n")
    sibling = comp_dir / "_future"
    sibling.write_text("#compdef futcmd\n")
    future = time.time() + 300
    os.utime(sibling, (future, future))

    assert load(tmp_path, [comp_dir], "oldcmd") == "_mytool"
    assert load(tmp_path, [comp_dir], "futcmd") == "_future"
    dir_mtime = comp_dir.stat().st_mtime_ns
    comp_file.write_text("#compdef newcmd\n")
    assert comp_dir.stat().st_mtime_ns == dir_mtime

    assert load(tmp_path, [comp_dir], "newcmd") == "_mytool"
    assert load(tmp_path, [comp_dir], "oldcmd") == ""


@needs_zsh
def test_replaced_completion_is_not_stale(tmp_path):
    old, new, link = tmp_path / "old", tmp_path / "new", tmp_path / "profile"
    completion(old, "mycmd", "_old")
    completion(new, "mycmd", "_new")
    link.symlink_to(old)
    assert load(tmp_path, [link], "mycmd") == "_old"
    link.unlink()
    link.symlink_to(new)
    assert load(tmp_path, [link], "mycmd") == "_new"


@needs_zsh
def test_plugin_compdefs_survive_an_earlier_system_compinit(tmp_path):
    start = ZSH_NIX.index("typeset -ga _nix_deferred_compdefs")
    end = ZSH_NIX.index('source "${pkgs.zsh-history-substring-search}')
    shim = ZSH_NIX[start:end].replace("''${", "${")
    before = f"autoload -Uz compinit; compinit -u -D\n{shim}\ncompdef _ls mycmd"
    assert load(tmp_path, [], "mycmd") == ""  # a dump that does not know mycmd
    assert load(tmp_path, [], "mycmd", before) == "_ls"


@needs_zsh
def test_bundle_completions_pass_compaudit_below_a_writable_store(tmp_path):
    bundle = tmp_path / "store/bundle"
    sub = re.search(r'"\$out/(.*)_terraform"$', ZSH_NIX, re.M)[1]
    entry = re.search(r'"\'\'\$\{0:A:h\}(.*)"\n\s+\$fpath', ZSH_NIX)[1]
    assert entry.strip("/") == sub.strip("/")
    assert "-e '/^fpath=/d'" in ZSH_NIX  # terraform.zsh would add the bundle root
    completion(bundle / sub, "terraform")
    (tmp_path / "store").chmod(0o777)
    folder = Path(f"{bundle}{entry}")
    assert load(tmp_path, [folder], "terraform") == "_terraform"
    audit = f"autoload -Uz +X compaudit; fpath=('{folder}'); compaudit && print secure"
    assert zsh(audit, tmp_path) == "secure"


@needs_zsh
@pytest.mark.parametrize("source", ["zshrc", "zsh_nix"])
def test_abbr_tmpdir_avoids_shared_tmp_and_untrusted_dirs(tmp_path, source):
    if source == "zshrc":
        text = (REPO_ROOT / "dot_config/zsh/dot_zshrc.tmpl").read_text()
        start = text.index("export ABBR_TMPDIR=")
        end = text.index('ABBR_USER_ABBREVIATIONS_FILE="$ZDOTDIR"/files/abbreviations')
        block = text[start:end]
    else:
        start = ZSH_NIX.index("export ABBR_TMPDIR=")
        end = ZSH_NIX.index('export ABBR_USER_ABBREVIATIONS_FILE="$ZDOTDIR"/files/abbreviations')
        block = ZSH_NIX[start:end].replace("''${", "${")
        assert "[[ -n $ABBR_TMPDIR ]] || return 1" in ZSH_NIX

    uid = os.getuid()
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    private_tmp = tmp_path / "private_tmp"
    private_tmp.mkdir(mode=0o700)
    gw_dir = tmp_path / "gw"
    gw_dir.mkdir(mode=0o770)
    ww_dir = tmp_path / "ww"
    ww_dir.mkdir(mode=0o777)
    gw_dir.chmod(0o770)
    ww_dir.chmod(0o777)
    link_dir = tmp_path / "runtime_link"
    link_dir.symlink_to(runtime)
    reg_file = tmp_path / "not_a_dir"
    reg_file.write_text("x")
    unsafe_home = tmp_path / "unsafe_home"
    unsafe_home.mkdir()
    unsafe_home.chmod(0o777)

    def run_block(home_dir: Path, **extra_env: str) -> str:
        env = {"HOME": str(home_dir), "PATH": os.environ["PATH"], **extra_env}
        return subprocess.run(
            [ZSH, "-f", "-u", "-c", f"{block}\nprint -r -- $ABBR_TMPDIR"],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.rstrip("\n")

    expected_fallback = f"{home}/.cache/zsh-abbr-{uid}/"

    # Prefer a valid XDG_RUNTIME_DIR, stripping any trailing slash.
    assert run_block(home, XDG_RUNTIME_DIR=str(runtime)) == f"{runtime}/zsh-abbr-{uid}/"
    assert run_block(home, XDG_RUNTIME_DIR=f"{runtime}/") == f"{runtime}/zsh-abbr-{uid}/"

    # Keep private per-user TMPDIR (macOS) when XDG_RUNTIME_DIR is unset.
    assert run_block(home, TMPDIR=str(private_tmp)) == f"{private_tmp}/zsh-abbr-{uid}/"

    # Never fall back to shared /tmp when XDG_RUNTIME_DIR and TMPDIR are unset or /tmp.
    assert run_block(home) == expected_fallback
    assert run_block(home, TMPDIR="/tmp") == expected_fallback

    # Reject symlinks (with or without trailing slash), files, missing, and writable dirs.
    for bad in (
        str(link_dir),
        f"{link_dir}/",
        str(reg_file),
        str(tmp_path / "missing"),
        str(gw_dir),
        str(ww_dir),
        "/tmp",
    ):
        assert run_block(home, XDG_RUNTIME_DIR=bad) == expected_fallback

    # Reject a directory owned by another user.
    if uid != 0:
        assert run_block(home, XDG_RUNTIME_DIR="/", TMPDIR="/") == expected_fallback

    # Unsafe XDG_CACHE_HOME falls through to $HOME/.cache when $HOME is safe.
    assert run_block(home, XDG_CACHE_HOME=str(ww_dir)) == expected_fallback

    # If even $HOME is writable by others, refuse to pick /tmp.
    assert run_block(unsafe_home) == ""


@needs_zsh
def test_zprofile_exports_the_homebrew_completion_folder(tmp_path):
    text = (REPO_ROOT / "dot_config/zsh/dot_zprofile.tmpl").read_text()
    block = re.search(r"^if \[\[ -d /opt/homebrew \]\]; then\n.*?^fi$", text, re.M | re.S)[0]
    block = block.replace("-d /opt/homebrew", "-d /")
    out = zsh(f"{block}\nprint -r -- $fpath[1]; '{ZSH}' -f -c 'print -r -- $FPATH'", tmp_path)
    first, inherited = out.splitlines()
    assert first == "/opt/homebrew/share/zsh/site-functions"
    assert inherited.startswith(first)


def test_git_plugin_takes_the_version_of_the_selected_git():
    assert "pkgs.git.version" not in ZSH_NIX
    assert "ZSH_CACHE_DIR=" in ZSH_NIX


@pytest.mark.parametrize(
    "spec_file,command",
    [("lang.lua.tmpl", "VimtexInverseSearch"), ("editing.lua", "ASToggle")],
)
def test_lazy_plugin_command_is_a_trigger(spec_file, command):
    text = (REPO_ROOT / "dot_config/nvim/lua/plugins" / spec_file).read_text()
    assert f'cmd = "{command}",' in text
