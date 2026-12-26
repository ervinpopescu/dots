"""Regression tests for the shell and editor startup changes."""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shlex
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
        assert '} && zplug "olets/zsh-abbr"' in block
    else:
        start = ZSH_NIX.index("export ABBR_TMPDIR=")
        end = ZSH_NIX.index('export ABBR_USER_ABBREVIATIONS_FILE="$ZDOTDIR"/files/abbreviations')
        block = ZSH_NIX[start:end].replace("''${", "${")
        assert "[[ -n $ABBR_TMPDIR ]] || return 1" in ZSH_NIX

    def run_block(
        home_dir: Path | None,
        *,
        interactive: bool = False,
        prefix: str = "",
        **extra_env: str,
    ) -> subprocess.CompletedProcess[str]:
        env = {"PATH": os.environ["PATH"]}
        # Apply HOME/XDG overrides after /etc/zsh/zshenv, which resets XDG_* on some hosts.
        setup = []
        if home_dir is None:
            setup.append("unset HOME")
        else:
            env["HOME"] = str(home_dir)
        setup.append("unset XDG_CACHE_HOME TMPDIR")
        for key, value in extra_env.items():
            setup.append(f"export {key}={shlex.quote(value)}")
        args = [ZSH, "-f", "-u"] + (["-i"] if interactive else []) + ["-c"]
        script = "\n".join(
            [
                *setup,
                "unsetopt extended_glob",
                "setopt glob_subst",
                'zplug() { print -r -- "ZPLUG:$*"; }',
                prefix,
                block,
                'print -r -- "ABBR=$ABBR_TMPDIR"',
            ]
        )
        return subprocess.run(
            [*args, script],
            env=env,
            check=True,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )

    def abbr_from(proc: subprocess.CompletedProcess[str]) -> tuple[str, bool]:
        lines = proc.stdout.splitlines()
        abbr = next(line.removeprefix("ABBR=") for line in lines if line.startswith("ABBR="))
        loaded = any(line.startswith("ZPLUG:olets/zsh-abbr") for line in lines)
        return abbr, loaded

    home = tmp_path / "home"
    home.mkdir(mode=0o700)

    # Normal start with unset XDG_CACHE_HOME and TMPDIR=/tmp never falls back to /tmp.
    res = run_block(home, TMPDIR="/tmp")
    abbr, loaded = abbr_from(res)
    expected_home = home / ".cache" / "zsh-abbr-tmp"
    assert abbr == f"{expected_home}/"
    assert (expected_home.stat().st_mode & 0o777) == 0o700
    assert res.stderr == ""
    assert loaded == (source == "zshrc")

    # Explicit XDG_CACHE_HOME (with trailing slash) and umask 000 creates mode 0700.
    cache_umask = tmp_path / "cache_umask"
    cache_umask.mkdir(mode=0o700)
    res = run_block(home, prefix="umask 000", XDG_CACHE_HOME=f"{cache_umask}/")
    abbr, loaded = abbr_from(res)
    target = cache_umask / "zsh-abbr-tmp"
    assert abbr == f"{target}/"
    assert (target.stat().st_mode & 0o777) == 0o700
    assert loaded == (source == "zshrc")

    # Paths with glob characters and spaces still pass.
    weird_cache = tmp_path / "cache (with) [chars]"
    weird_cache.mkdir(mode=0o700)
    abbr, _ = abbr_from(run_block(home, XDG_CACHE_HOME=str(weird_cache)))
    assert abbr == f"{weird_cache}/zsh-abbr-tmp/"

    # Writable dirs (0777, 0775, 0757, 0720, 0702) are rejected and warn only when interactive.
    for mode in (0o777, 0o775, 0o757, 0o720, 0o702):
        cache = tmp_path / f"bad_mode_{mode:o}"
        cache.mkdir(mode=0o700)
        bad = cache / "zsh-abbr-tmp"
        bad.mkdir()
        bad.chmod(mode)
        quiet = run_block(home, XDG_CACHE_HOME=str(cache))
        assert abbr_from(quiet) == ("", False)
        assert quiet.stderr == ""
        noisy = run_block(home, interactive=True, XDG_CACHE_HOME=str(cache))
        assert abbr_from(noisy) == ("", False)
        assert "zsh-abbr skipped" in noisy.stderr

    # Symlink (valid target or dangling) and regular file are rejected.
    sym_cache = tmp_path / "sym_cache"
    sym_cache.mkdir(mode=0o700)
    (sym_cache / "zsh-abbr-tmp").symlink_to(expected_home)
    assert abbr_from(run_block(home, XDG_CACHE_HOME=str(sym_cache))) == ("", False)

    dangling_cache = tmp_path / "dangling_cache"
    dangling_cache.mkdir(mode=0o700)
    (dangling_cache / "zsh-abbr-tmp").symlink_to(tmp_path / "does-not-exist")
    assert abbr_from(run_block(home, XDG_CACHE_HOME=str(dangling_cache))) == ("", False)

    file_cache = tmp_path / "file_cache"
    file_cache.mkdir(mode=0o700)
    (file_cache / "zsh-abbr-tmp").write_text("x")
    assert abbr_from(run_block(home, XDG_CACHE_HOME=str(file_cache))) == ("", False)

    # Unset XDG_CACHE_HOME and HOME are rejected cleanly.
    res = run_block(None, interactive=True)
    assert abbr_from(res) == ("", False)
    assert "zsh-abbr skipped" in res.stderr

    # Other owner: root-owned / fails the extracted qualifier and XDG_CACHE_HOME=/.
    if os.getuid() != 0:
        glob_line = next(line for line in block.splitlines() if "(#qN/Uf:go-w:)" in line).strip()
        out = subprocess.run(
            [
                ZSH,
                "-f",
                "-c",
                f'setopt extended_glob no_glob_subst; dir="/"; {glob_line}; print $#ok',
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        assert out == "0"
        res = run_block(home, interactive=True, XDG_CACHE_HOME="/")
        assert abbr_from(res) == ("", False)
        assert "zsh-abbr skipped" in res.stderr

    # Two shells starting at the same time both succeed with mode 0700.
    race_cache = tmp_path / "race_cache"
    race_cache.mkdir(mode=0o700)
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    cmd = [
        ZSH,
        "-f",
        "-u",
        "-c",
        (
            f"export XDG_CACHE_HOME={shlex.quote(str(race_cache))}\n"
            'zplug() { print -r -- "ZPLUG:$*"; }\n'
            f'{block}\nprint -r -- "ABBR=$ABBR_TMPDIR"'
        ),
    ]
    p1 = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    p2 = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for proc in (p1, p2):
        stdout, stderr = proc.communicate(timeout=10)
        assert proc.returncode == 0
        assert stderr == ""
        assert f"ABBR={race_cache}/zsh-abbr-tmp/" in stdout.splitlines()
    assert ((race_cache / "zsh-abbr-tmp").stat().st_mode & 0o777) == 0o700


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
