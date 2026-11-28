#!/usr/bin/env python3
"""Regression test for concurrent cycle-deploy state updates."""

import importlib.machinery
import importlib.util
import multiprocessing
import tempfile
from pathlib import Path


SCRIPT = Path(__file__).parents[1] / "bin" / "executable_cycle-deploy-branches"
LOADER = importlib.machinery.SourceFileLoader("cycle_deploy_branches", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def update(state_file: str, branch: str, ready: multiprocessing.Barrier) -> None:
    manager = MODULE.StateManager(state_file, "test-repo")
    ready.wait()
    manager.update_branch(branch, "passed", "commit", "commit", branch, "/tmp")


def main() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        state_file = str(Path(temp_dir) / "state.json")
        ready = multiprocessing.Barrier(2)
        processes = [
            multiprocessing.Process(target=update, args=(state_file, branch, ready))
            for branch in ("branch-one", "branch-two")
        ]
        for process in processes:
            process.start()
        for process in processes:
            process.join()
            assert process.exitcode == 0

        state = MODULE.StateManager(state_file, "test-repo").load()
        assert set(state["branches"]) == {"branch-one", "branch-two"}


if __name__ == "__main__":
    main()
    print("PASS: concurrent state updates preserve both branches")
