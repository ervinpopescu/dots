"""Regression tests for the shell and editor startup changes."""

from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

spec = importlib.util.spec_from_file_location("startup", REPO_ROOT / "tests/bench/startup.py")
startup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(startup)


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
