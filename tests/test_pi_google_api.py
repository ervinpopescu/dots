"""Tests for the isolated Google API Pi launcher."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "nix/scripts/pi-google-api.py"


def _make_stub_pi(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "stub-bin"
    bin_dir.mkdir(exist_ok=True)
    stub = bin_dir / "pi"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        'print(json.dumps({"agent_dir": os.environ.get("PI_CODING_AGENT_DIR"), '
        '"args": sys.argv[1:]}))\n'
    )
    stub.chmod(0o755)
    return bin_dir


def _run(home: Path, bin_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    env.pop("PI_CODING_AGENT_DIR", None)
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def test_isolates_google_config_and_execs_pi(tmp_path: Path):
    src = tmp_path / ".pi/agent"
    src.mkdir(parents=True)
    (src / "auth.json").write_text(
        json.dumps(
            {
                "google": {"type": "api_key", "key": "dummy-google-key"},
                "openai-codex": {"type": "oauth", "access": "dummy-codex-token"},
                "claude-bridge": {"type": "api_key", "key": "not-used"},
            }
        )
    )
    (src / "models.json").write_text(
        json.dumps(
            {
                "providers": {
                    "google": {"modelOverrides": {"gemini-4-neon": {"contextWindow": 500000}}},
                    "llamacpp": {"apiKey": "none", "models": []},
                    "splash": {"apiKey": "none", "models": []},
                }
            }
        )
    )
    (src / "models-store.json").write_text(
        json.dumps(
            {
                "google": {"checkedAt": 200, "models": [{"id": "gemini-helium"}]},
                "openai-codex": {"checkedAt": 200, "models": []},
            }
        )
    )

    bin_dir = _make_stub_pi(tmp_path)
    res = _run(tmp_path, bin_dir, "--mode", "rpc", "--offline")
    assert res.returncode == 0, res.stderr

    dst = tmp_path / ".pi/agent-google-api"
    payload = json.loads(res.stdout)
    assert payload == {"agent_dir": str(dst), "args": ["--mode", "rpc", "--offline"]}

    assert stat.S_IMODE(dst.stat().st_mode) == 0o700
    for name in ("auth.json", "models.json", "settings.json", "models-store.json"):
        assert stat.S_IMODE((dst / name).stat().st_mode) == 0o600

    assert json.loads((dst / "auth.json").read_text()) == {
        "google": {"type": "api_key", "key": "dummy-google-key"}
    }
    assert json.loads((dst / "models.json").read_text()) == {
        "providers": {"google": {"modelOverrides": {"gemini-4-neon": {"contextWindow": 500000}}}}
    }
    assert json.loads((dst / "settings.json").read_text())["packages"] == []
    assert json.loads((dst / "settings.json").read_text())["defaultProvider"] == "google"
    assert json.loads((dst / "models-store.json").read_text()) == {
        "google": {"checkedAt": 200, "models": [{"id": "gemini-helium"}]}
    }

    before = {name: (dst / name).stat() for name in ("auth.json", "models.json", "settings.json")}
    res2 = _run(tmp_path, bin_dir, "--version")
    assert res2.returncode == 0, res2.stderr
    for name, st in before.items():
        after = (dst / name).stat()
        assert (after.st_ino, after.st_mtime_ns) == (st.st_ino, st.st_mtime_ns)


def test_preserves_fresher_store_and_strips_non_google_keys(tmp_path: Path):
    src = tmp_path / ".pi/agent"
    dst = tmp_path / ".pi/agent-google-api"
    src.mkdir(parents=True)
    dst.mkdir(parents=True)
    (src / "models-store.json").write_text(
        json.dumps({"google": {"checkedAt": 100, "models": [{"id": "old"}]}})
    )
    (dst / "models-store.json").write_text(
        json.dumps(
            {
                "google": {"checkedAt": 300, "models": [{"id": "new"}]},
                "anthropic": {"checkedAt": 300, "models": []},
            }
        )
    )

    bin_dir = _make_stub_pi(tmp_path)
    res = _run(tmp_path, bin_dir, "--version")
    assert res.returncode == 0, res.stderr
    assert json.loads((dst / "models-store.json").read_text()) == {
        "google": {"checkedAt": 300, "models": [{"id": "new"}]}
    }

    # Removing google from source clears dst auth.json on next launch.
    (dst / "auth.json").write_text(json.dumps({"google": {"type": "api_key", "key": "old"}}))
    res = _run(tmp_path, bin_dir, "--version")
    assert res.returncode == 0, res.stderr
    assert json.loads((dst / "auth.json").read_text()) == {}


def test_leaves_existing_auth_on_corrupt_source_and_skips_symlinks(tmp_path: Path):
    src = tmp_path / ".pi/agent"
    dst = tmp_path / ".pi/agent-google-api"
    src.mkdir(parents=True)
    dst.mkdir(parents=True)
    (src / "auth.json").write_text("{broken")
    (dst / "auth.json").write_text(json.dumps({"google": {"type": "api_key", "key": "keep"}}))
    victim = tmp_path / "victim.json"
    victim.write_text('{"keep": true}\n')
    (dst / "models.json").symlink_to(victim)

    bin_dir = _make_stub_pi(tmp_path)
    res = _run(tmp_path, bin_dir, "--version")
    assert res.returncode == 0, res.stderr
    assert "invalid JSON object" in res.stderr
    assert "refusing to replace non-regular path" in res.stderr
    assert json.loads((dst / "auth.json").read_text()) == {
        "google": {"type": "api_key", "key": "keep"}
    }
    assert (dst / "models.json").is_symlink()
    assert victim.read_text() == '{"keep": true}\n'


def test_errors_when_pi_not_found(tmp_path: Path):
    env = os.environ.copy()
    env["HOME"] = str(tmp_path)
    env["PATH"] = ""
    res = subprocess.run(
        [sys.executable, str(SCRIPT), "--version"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert res.returncode == 127
    assert "pi CLI not found" in res.stderr
