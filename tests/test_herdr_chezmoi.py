from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TARGET_REL = Path(".local/state/herdr/client/endpoints.json")
MODIFY_TMPL_REL = Path(
    "private_dot_local/private_state/herdr/client/modify_private_endpoints.json.tmpl"
)
SEED_ID = hashlib.sha256(b"herdr-machine:hetzner:pilot").hexdigest()[:32]
SEED_ENTRY = {
    "id": SEED_ID,
    "label": "hetzner/pilot",
    "target": "hetzner",
    "session": "pilot",
    "enabled": True,
}


def _load_legacy_chezmoiignore() -> str:
    parity_path = REPO_ROOT / "nix/scripts/check-chezmoi-parity.py"
    spec = importlib.util.spec_from_file_location("_herdr_parity", parity_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return str(mod.LEGACY_CHEZMOIIGNORE)


def _legacy_source(tmp_path: Path) -> Path:
    """Build a minimal chezmoi source using the pre-handoff .chezmoiignore so
    the transitional modify_private_endpoints.json.tmpl stays tested end to end."""
    src = tmp_path / "legacy-source"
    dst = src / MODIFY_TMPL_REL
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / MODIFY_TMPL_REL, dst)
    (src / ".chezmoiignore").write_text(_load_legacy_chezmoiignore())
    return src


def _profile_data(profile: str) -> str:
    return json.dumps(
        {
            "machine": profile,
            "hostname": "aslan" if profile == "hetzner" else profile,
            "is_lenovo": profile == "lenovo",
            "is_cloudtop": profile == "cloudtop",
            "is_macbook": profile == "macbook",
            "is_hp": profile == "hp",
            "is_hetzner": profile == "hetzner",
            "is_server": profile == "hetzner",
            "is_linux": profile != "macbook",
            "is_arch": profile in {"lenovo", "hetzner"},
            "has_wayland": profile == "lenovo",
            "has_battery": profile in {"lenovo", "macbook", "hp"},
        }
    )


def _chezmoi(
    dest: Path,
    cfg: Path,
    profile: str,
    *args: str,
    source: Path = REPO_ROOT,
    env_override: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["HOME"] = str(dest)
    env["XDG_CONFIG_HOME"] = str(dest / ".config")
    env["XDG_CACHE_HOME"] = str(dest / ".cache")
    env["XDG_STATE_HOME"] = str(dest / ".local/state")
    if env_override:
        env.update(env_override)
    chezmoi_bin = shutil.which("chezmoi")
    assert chezmoi_bin
    return subprocess.run(
        [
            chezmoi_bin,
            "--config",
            str(cfg),
            "--source",
            str(source),
            "--destination",
            str(dest),
            "--override-data",
            _profile_data(profile),
            *args,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )


def test_modify_herdr_endpoints_renders_clean_shell() -> None:
    assert re.fullmatch(r"[0-9a-f]{32}", SEED_ID)
    tmpl = (
        REPO_ROOT
        / "private_dot_local/private_state/herdr/client/modify_private_endpoints.json.tmpl"
    )
    rendered = subprocess.run(
        ["chezmoi", "-S", str(REPO_ROOT), "execute-template", "--file", str(tmpl)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert SEED_ID in rendered
    subprocess.run(["bash", "-n"], input=rendered, text=True, check=True)
    shellcheck = shutil.which("shellcheck")
    if shellcheck:
        subprocess.run(
            [shellcheck, "--severity=warning", "-"],
            input=rendered,
            text=True,
            check=True,
        )


@pytest.mark.parametrize("profile", ["lenovo", "cloudtop", "macbook", "hp"])
def test_chezmoi_manages_herdr_endpoints_on_non_server_profiles(
    tmp_path: Path, profile: str
) -> None:
    cfg = tmp_path / "chezmoi.toml"
    cfg.write_text("")
    legacy_managed = _chezmoi(
        tmp_path / "home",
        cfg,
        profile,
        "managed",
        "--include=all",
        source=_legacy_source(tmp_path),
    ).stdout.splitlines()
    assert str(TARGET_REL) in legacy_managed

    # Active .chezmoiignore hands .local/** over to Home Manager (seedHerdrMachines).
    active_managed = _chezmoi(
        tmp_path / "home", cfg, profile, "managed", "--include=all"
    ).stdout.splitlines()
    assert str(TARGET_REL) not in active_managed


def test_chezmoi_ignores_herdr_endpoints_on_hetzner(tmp_path: Path) -> None:
    cfg = tmp_path / "chezmoi.toml"
    cfg.write_text("")
    for source in (REPO_ROOT, _legacy_source(tmp_path)):
        managed = _chezmoi(
            tmp_path / "home", cfg, "hetzner", "managed", "--include=all", source=source
        ).stdout.splitlines()
        assert not any(
            path == ".local/state" or path.startswith(".local/state/") for path in managed
        )


def test_chezmoi_apply_seeds_merges_and_preserves_herdr_endpoints(tmp_path: Path) -> None:
    src = _legacy_source(tmp_path)
    dest = tmp_path / "home"
    dest.mkdir()
    cfg = tmp_path / "chezmoi.toml"
    cfg.write_text("")
    target = dest / TARGET_REL

    # 1. Dry-run previews creation without writing the file.
    dry = _chezmoi(
        dest,
        cfg,
        "cloudtop",
        "apply",
        "--dry-run",
        "--verbose",
        "--parent-dirs",
        str(target),
        source=src,
    )
    assert "hetzner/pilot" in dry.stdout
    assert not target.exists()

    # 2. Fresh apply creates a mode-0600 file with the hetzner/pilot profile.
    _chezmoi(dest, cfg, "cloudtop", "apply", "--force", "--parent-dirs", str(target), source=src)
    assert target.is_file()
    assert (target.stat().st_mode & 0o777) == 0o600
    assert json.loads(target.read_text()) == {"version": 1, "ssh": [SEED_ENTRY]}

    # Validate generated catalog with the real herdr binary when available.
    herdr_bin = shutil.which("herdr")
    if herdr_bin:
        env = dict(os.environ, XDG_STATE_HOME=str(dest / ".local/state"))
        listed = subprocess.run(
            [herdr_bin, "machine", "list", "--json"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        entries = json.loads(listed.stdout)
        assert len(entries) == 1
        assert entries[0]["id"] == SEED_ID
        assert entries[0]["label"] == "hetzner/pilot"
        assert entries[0]["target"] == "hetzner"
        assert entries[0]["session"] == "pilot"
        assert entries[0]["enabled"] is True

    # 3. Re-applying produces zero diff and preserves file mtime.
    mtime_before = target.stat().st_mtime_ns
    diff = _chezmoi(dest, cfg, "cloudtop", "diff", str(target), source=src)
    assert diff.stdout == ""
    _chezmoi(dest, cfg, "cloudtop", "apply", "--force", str(target), source=src)
    assert target.stat().st_mtime_ns == mtime_before

    # 4. Customized matching target+session entry (different ID, label, disabled) is preserved verbatim.
    customized_raw = (
        json.dumps(
            {
                "version": 1,
                "ssh": [
                    {
                        "id": "1" * 32,
                        "label": "aslan-custom",
                        "target": "hetzner",
                        "session": "pilot",
                        "enabled": False,
                    }
                ],
            },
            indent=4,
        )
        + "\n"
    )
    target.write_text(customized_raw)
    os.chmod(target, 0o600)
    assert _chezmoi(dest, cfg, "cloudtop", "diff", str(target), source=src).stdout == ""
    _chezmoi(dest, cfg, "cloudtop", "apply", "--force", str(target), source=src)
    assert target.read_text() == customized_raw

    # 5. Merges alongside existing entries (including hetzner default session).
    existing = {
        "version": 1,
        "ssh": [
            {
                "id": "2" * 32,
                "label": "hetzner",
                "target": "hetzner",
                "enabled": True,
            },
            {
                "id": "3" * 32,
                "label": "other",
                "target": "other-host",
                "session": "main",
                "enabled": True,
            },
        ],
    }
    target.write_text(json.dumps(existing, indent=2) + "\n")
    _chezmoi(dest, cfg, "cloudtop", "apply", "--force", str(target), source=src)
    assert (target.stat().st_mode & 0o777) == 0o600
    assert json.loads(target.read_text()) == {
        "version": 1,
        "ssh": [*existing["ssh"], SEED_ENTRY],
    }

    # 6. Unsupported schema versions and invalid JSON are preserved verbatim without failing.
    for raw in ('{"version": 2, "ssh": []}\n', "not json"):
        target.write_text(raw)
        diff_res = _chezmoi(dest, cfg, "cloudtop", "diff", str(target), source=src)
        assert diff_res.stdout == ""
        assert "skipping" in diff_res.stderr
        _chezmoi(dest, cfg, "cloudtop", "apply", "--force", str(target), source=src)
        assert target.read_text() == raw

    # 7. Missing jq leaves an existing file intact and does not create a missing one.
    no_jq_bin = tmp_path / "no-jq-bin"
    no_jq_bin.mkdir()
    for tool in ("bash", "cat", "mktemp", "rm"):
        resolved = shutil.which(tool)
        assert resolved
        (no_jq_bin / tool).symlink_to(resolved)

    valid_raw = json.dumps(existing, indent=2) + "\n"
    target.write_text(valid_raw)
    no_jq_existing = _chezmoi(
        dest,
        cfg,
        "cloudtop",
        "diff",
        str(target),
        source=src,
        env_override={"PATH": str(no_jq_bin)},
    )
    assert no_jq_existing.stdout == ""
    assert "jq not found" in no_jq_existing.stderr

    target.unlink()
    no_jq_missing = _chezmoi(
        dest,
        cfg,
        "cloudtop",
        "apply",
        "--force",
        str(target),
        source=src,
        env_override={"PATH": str(no_jq_bin)},
    )
    assert "jq not found" in no_jq_missing.stderr
    assert not target.exists()
