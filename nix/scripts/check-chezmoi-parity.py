#!/usr/bin/env python3
"""Compare legacy chezmoi output against a Nix Home Manager home-files tree.

This verifier is used in two ways:
1. Directly inside `nix flake check` (`checks.<system>.chezmoi-parity`), where
   `--hm-files` points to the real built `activationPackage/home-files` tree.
2. Imported by `tests/test_nix_migration.py` for fast local pytest runs without
   requiring the Nix CLI on the host.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

LEGACY_CHEZMOIIGNORE = """\
README.md
AGENTS.md
SESSION.md
LICENSE
flake.nix
flake.lock
justfile
.sops.yaml
nix/**
secrets/**
ruff.toml
tmp
configs
system/**
patches/**
tests/**
markdown/**
secrets.age
pkgs
.agents/cloudtop.md.age
**/__pycache__/**
**/**.log

{{ if not .is_macbook }}
.config/npm/npmrc
.config/vim/vimrc
{{ end }}

.config/qtile/json/keys.json

{{ if not .is_lenovo }}
bin/battery-notification.py
{{ end }}

{{ if not .is_macbook }}
bin/dismiss-keychain-prompts
bin/calibre-books-sync
{{ end }}

{{ if not .is_hetzner }}
.config/notify
.config/systemd/**
bin/notify-alert.sh
bin/systemd-notify-failure.sh
{{ end }}

{{ if .is_hetzner }}
.ssh/config.d/hetzner
.local/state
.local/state/**
{{ end }}

{{ if not .is_cloudtop }}
.chrome-remote-desktop-session
.config/zsh/env/cloudtop.zsh
bin/send_cmd_tmux.py
{{ end }}

{{ if .is_cloudtop }}
.config/conky/**
.gemini/config/hooks.json
.gemini/config/skills.json
{{ end }}

{{ if not .is_linux }}
.config/lf/**
bin/lfub
{{ end }}

{{ if .is_server }}
.config/alacritty/**
{{ end }}

{{ if or .is_macbook .is_server }}
.config/Code/**
.config/Code - OSS/**
.config/conky/**
.config/dunst/**
.config/libinput-gestures.conf
.config/md-preview/**
.config/nwg-launchers/**
.config/picom.conf
.config/qtile/**
.config/rofi/**
.config/spicetify/**
.config/VSCodium/**
.config/X11/**
.config/zathura/**
bin/alacritty-nemo
bin/autostart.sh
bin/autostart-wl.sh
bin/birthday-notification.sh
bin/bookmarks.py
bin/bookmarkthis.py
bin/brightnessctl.sh
bin/bt-archnet.sh
bin/bt-bat.py
bin/change_theme.py
bin/check-qtile-version.sh
bin/generate_primary_wallpaper.py
bin/hide-show-bar.sh
bin/libinput-gestures-start.sh
bin/location.py
bin/lock_and_sleep.sh
bin/md-preview.py
bin/mediactl.sh
bin/mutevol.sh
bin/netspeed.sh
bin/orar.py
bin/password-window.py
bin/pkg_remove_fzf.sh
bin/qt_html.py
bin/qtilekeys.py
bin/reboot-to-win.sh
bin/rofi-wallpaper
bin/run_wall.sh
bin/run_wall_wl.sh
bin/second_display.sh
bin/start-spotify.py
bin/suspend-toggle
bin/switch_windows_in_group.py
bin/systray_profile.py
bin/tail-qtile-log.sh
bin/volctl.sh
bin/wallpaper.sh
bin/wallpaper-wl.sh
bin/watcher.py
{{ end }}

{{ if or .is_macbook .is_server }}
bin/change_wallpaper.sh
bin/dw-playground.sh
bin/network-text.sh
bin/search_phone.sh
bin/teriyaki.sh
bin/transmission-open
bin/update-qtile.py
bin/volleyball.py
{{ end }}

{{ if not .is_macbook }}
.config/flashspace/**
.config/herdr-nvim/**
.config/karabiner/**
Library/**
bin/gen-image
bin/llm
models/**
{{ end }}
"""

PROFILES: dict[str, dict[str, object]] = {
    "lenovo": {
        "machine": "lenovo",
        "hostname": "lenovo",
        "is_lenovo": True,
        "is_cloudtop": False,
        "is_macbook": False,
        "is_hp": False,
        "is_hetzner": False,
        "is_server": False,
        "is_linux": True,
        "is_arch": True,
        "has_wayland": True,
        "has_battery": True,
        "os": "linux",
        "home_dir": "/home/ervin",
    },
    "cloudtop": {
        "machine": "cloudtop",
        "hostname": "cloudtop",
        "is_lenovo": False,
        "is_cloudtop": True,
        "is_macbook": False,
        "is_hp": False,
        "is_hetzner": False,
        "is_server": False,
        "is_linux": True,
        "is_arch": False,
        "has_wayland": False,
        "has_battery": False,
        "os": "linux",
        "home_dir": "/home/cloudtop-user",
    },
    "hp": {
        "machine": "hp",
        "hostname": "hp",
        "is_lenovo": False,
        "is_cloudtop": False,
        "is_macbook": False,
        "is_hp": True,
        "is_hetzner": False,
        "is_server": False,
        "is_linux": True,
        "is_arch": False,
        "has_wayland": False,
        "has_battery": True,
        "os": "linux",
        "home_dir": "/home/ervin",
    },
    "aslan": {
        "machine": "hetzner",
        "hostname": "aslan",
        "is_lenovo": False,
        "is_cloudtop": False,
        "is_macbook": False,
        "is_hp": False,
        "is_hetzner": True,
        "is_server": True,
        "is_linux": True,
        "is_arch": True,
        "has_wayland": False,
        "has_battery": False,
        "os": "linux",
        "home_dir": "/home/ervin",
    },
    "macbook": {
        "machine": "macbook",
        "hostname": "macbook",
        "is_lenovo": False,
        "is_cloudtop": False,
        "is_macbook": True,
        "is_hp": False,
        "is_hetzner": False,
        "is_server": False,
        "is_linux": False,
        "is_arch": False,
        "has_wayland": False,
        "has_battery": True,
        "os": "darwin",
        "home_dir": "/Users/ervin",
    },
}

JSON_PARITY_PATHS = {
    ".claude/settings.json",
    ".codex/hooks.json",
    ".gemini/config/hooks.json",
    ".gemini/config/skills.json",
    ".gemini/settings.json",
    ".pi/agent/keybindings.json",
    ".pi/agent/models.json",
    ".pi/agent/settings.json",
}

OUT_OF_STORE_SYMLINK_PATHS = {
    ".claude/CLAUDE.md",
    ".codex/AGENTS.md",
    ".gemini/GEMINI.md",
    ".config/Code/User/settings.json",
    ".config/Code - OSS/User/settings.json",
}

ZSH_SECRET_EXPORT_PREFIXES = (
    "export OPENSUBTITLES_USERNAME=",
    "export OPENSUBTITLES_PASSWORD=",
    "export OPENSUBTITLES_API_KEY=",
    "export TSTRUCT_TOKEN=",
    "export OPENWEATHER_API_KEY=",
    "export FACT_TABLE=",
)

ZSH_SECRETS_LOADER = (
    "# Runtime and sops-nix managed secrets (mode 0600, never stored in /nix/store).\n"
    'if [[ -r "${ZDOTDIR:-$XDG_CONFIG_HOME/zsh}/env/secrets.zsh" ]]; then\n'
    '  source "${ZDOTDIR:-$XDG_CONFIG_HOME/zsh}/env/secrets.zsh"\n'
    "fi\n"
    'if [[ -r "${ZDOTDIR:-$XDG_CONFIG_HOME/zsh}/env/secrets.local.zsh" ]]; then\n'
    '  source "${ZDOTDIR:-$XDG_CONFIG_HOME/zsh}/env/secrets.local.zsh"\n'
    "fi\n"
)


def _write_chezmoi_config(
    cfg_path: Path,
    source_dir: Path,
    profile: str,
    *,
    fact_table: str = "TEST_FACT_TABLE",
) -> None:
    meta = PROFILES[profile]
    lines = [f'sourceDir = "{source_dir}"', "[data]"]
    for key in (
        "machine",
        "hostname",
        "is_lenovo",
        "is_cloudtop",
        "is_macbook",
        "is_hp",
        "is_hetzner",
        "is_server",
        "is_linux",
        "is_arch",
        "has_wayland",
        "has_battery",
    ):
        val = meta[key]
        if isinstance(val, bool):
            lines.append(f"  {key} = {str(val).lower()}")
        else:
            lines.append(f'  {key} = "{val}"')
    lines.extend(
        [
            '  openweather_api_key = "TEST_OPENWEATHER_KEY"',
            '  opensubtitles_api_key = "TEST_OPENSUBTITLES_KEY"',
            '  opensubtitles_username = "TEST_OPENSUBTITLES_USER"',
            '  opensubtitles_password = "TEST_OPENSUBTITLES_PASS"',
            '  tstruct_token = "TEST_TSTRUCT_TOKEN"',
            '  gemini_api_key = "TEST_GEMINI_KEY"',
            f'  fact_table = "{fact_table if profile == "cloudtop" else ""}"',
        ]
    )
    cfg_path.write_text("\n".join(lines) + "\n")


def _prepare_legacy_source(repo: Path, dst: Path) -> None:
    shutil.copytree(
        repo,
        dst,
        ignore=shutil.ignore_patterns(
            ".git",
            ".worktrees",
            "tmp",
            "__pycache__",
            ".pytest_cache",
            ".ruff_cache",
            "node_modules",
        ),
    )
    # Source trees inside /nix/store are read-only; make the temporary copy
    # owner-writable so .chezmoiignore can be replaced and cleanup succeeds.
    for root, dirs, files in os.walk(dst):
        root_path = Path(root)
        os.chmod(root_path, os.stat(root_path).st_mode | stat.S_IWUSR | stat.S_IXUSR)
        for name in dirs:
            p = root_path / name
            if not p.is_symlink():
                os.chmod(p, os.stat(p).st_mode | stat.S_IWUSR | stat.S_IXUSR)
        for name in files:
            p = root_path / name
            if not p.is_symlink():
                os.chmod(p, os.stat(p).st_mode | stat.S_IWUSR)
    (dst / ".chezmoiignore").write_text(LEGACY_CHEZMOIIGNORE)
    # Strip the age-encrypted Cloudtop include in the temporary sandbox copy
    # because sandboxed parity runs have no age private key and Home Manager
    # intentionally never decrypts cloudtop.md.age into /nix/store.
    agents_tmpl = dst / "dot_agents/AGENTS.md.tmpl"
    if agents_tmpl.is_file():
        encrypted_block = (
            "{{- if .is_cloudtop }}\n\n"
            '{{ include "dot_agents/cloudtop.md.age" | decrypt | trim }}\n'
            "{{- end }}\n"
        )
        agents_tmpl.write_text(agents_tmpl.read_text().replace(encrypted_block, ""))
    # The Nix Linux build sandbox has no /usr/bin/env; rewrite bash shebangs on
    # temporary modify_* scripts to the resolved bash binary so chezmoi apply
    # can execute them inside sandboxed parity checks.
    bash_bin = shutil.which("bash")
    if bash_bin:
        for mod_script in dst.rglob("modify_*"):
            if mod_script.is_file() and not mod_script.is_symlink():
                content = mod_script.read_text()
                if content.startswith("#!/usr/bin/env bash\n"):
                    mod_script.write_text(
                        f"#!{bash_bin}\n" + content.removeprefix("#!/usr/bin/env bash\n")
                    )


def run_chezmoi_apply_legacy(
    repo: Path,
    profile: str,
    dest: Path,
    *,
    home_dir: str | None = None,
    chezmoi_bin: str = "chezmoi",
) -> None:
    """Apply legacy (pre-Nix-handoff) chezmoi configuration into `dest`."""
    meta = PROFILES[profile]
    effective_home = home_dir or str(meta["home_dir"])
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        legacy_src = td_path / "source"
        _prepare_legacy_source(repo, legacy_src)
        cfg_path = td_path / "chezmoi.toml"
        _write_chezmoi_config(cfg_path, legacy_src, profile)
        override = json.dumps(
            {
                "chezmoi": {
                    "os": meta["os"],
                    "homeDir": effective_home,
                    "hostname": meta["hostname"],
                }
            }
        )
        dest.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["HOME"] = str(td_path / "fake-home")
        env["XDG_CACHE_HOME"] = str(td_path / "cache")
        Path(env["HOME"]).mkdir(parents=True, exist_ok=True)
        Path(env["XDG_CACHE_HOME"]).mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                chezmoi_bin,
                "--config",
                str(cfg_path),
                "--source",
                str(legacy_src),
                "--destination",
                str(dest),
                "--cache",
                str(td_path / "chezmoi-cache"),
                "--override-data",
                override,
                "--no-tty",
                "apply",
                "--exclude=scripts,encrypted",
                "--force",
            ],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )


def list_active_chezmoi_managed(
    repo: Path,
    profile: str,
    *,
    home_dir: str | None = None,
    chezmoi_bin: str = "chezmoi",
    include: str = "files,symlinks",
) -> set[str]:
    """Return destination paths still managed by active chezmoi."""
    meta = PROFILES[profile]
    effective_home = home_dir or str(meta["home_dir"])
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        cfg_path = td_path / "chezmoi.toml"
        _write_chezmoi_config(cfg_path, repo, profile)
        dest = td_path / "dest"
        dest.mkdir()
        override = json.dumps(
            {
                "chezmoi": {
                    "os": meta["os"],
                    "homeDir": effective_home,
                    "hostname": meta["hostname"],
                }
            }
        )
        env = dict(os.environ)
        env["HOME"] = str(td_path / "fake-home")
        env["XDG_CACHE_HOME"] = str(td_path / "cache")
        Path(env["HOME"]).mkdir(parents=True, exist_ok=True)
        Path(env["XDG_CACHE_HOME"]).mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [
                chezmoi_bin,
                "--config",
                str(cfg_path),
                "--source",
                str(repo),
                "--destination",
                str(dest),
                "--cache",
                str(td_path / "chezmoi-cache"),
                "--override-data",
                override,
                "--no-tty",
                "managed",
                f"--include={include}",
            ],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )
        return {line.strip() for line in proc.stdout.splitlines() if line.strip()}


def _walk_tree(root: Path) -> set[str]:
    """Collect all managed file/symlink relative paths under `root`.

    Follows symlinks to directories (Home Manager links whole skill directories
    as directory symlinks) while keeping leaf symlinks (including dangling
    out-of-store symlinks like Code settings.json) as leaf entries.
    """
    entries: set[str] = set()

    def _visit(current: Path) -> None:
        for child in sorted(current.iterdir()):
            rel = str(child.relative_to(root))
            if child.is_symlink():
                if child.is_dir():
                    _visit(child)
                else:
                    entries.add(rel)
            elif child.is_dir():
                _visit(child)
            elif child.is_file():
                entries.add(rel)

    if root.exists():
        _visit(root)
    return entries


def _is_still_chezmoi_owned(rel: str, profile: str) -> bool:
    return False


def _is_intentionally_omitted_from_hm(rel: str, profile: str) -> bool:
    # Cloudtop's AGENTS.md files are assembled at activation from the public
    # templates plus the decrypted cloudtop.md.age, so they are not in home-files.
    if profile == "cloudtop" and rel in {".agents/AGENTS.md", ".pi/agent/AGENTS.md"}:
        return True
    # Herdr's endpoints.json is seeded as a writable runtime catalog during
    # Home Manager activation (seedHerdrMachines) rather than symlinked read-only.
    if not PROFILES[profile]["is_server"] and rel == ".local/state/herdr/client/endpoints.json":
        return True
    # Herdr rewrites config.toml itself, so it is seeded once as a writable
    # file during activation (seedHerdrConfig) rather than linked read-only.
    if rel == ".config/herdr/config.toml":
        return True
    # Agent settings.json files are synced as writable regular files during
    # activation (syncAgentSettings) so runtime /effort, /model, and UI edits
    # do not hit EACCES against /nix/store.
    if rel in {
        ".pi/agent/settings.json",
        ".claude/settings.json",
        ".gemini/settings.json",
    }:
        return True
    # Karabiner-Elements edits karabiner.json at runtime; macbook seeds it as
    # a writable file during activation (initializeKarabinerConfig).
    if profile == "macbook" and rel == ".config/karabiner/karabiner.json":
        return True
    # Non-Arch hosts only receive an empty command_not_found_handler.zsh from
    # chezmoi and never source it in .zshrc; Home Manager omits it on non-Arch.
    return (
        not PROFILES[profile]["is_arch"] and rel == ".config/zsh/rc/command_not_found_handler.zsh"
    )


def _is_optional_nix_only(rel: str, profile: str) -> bool:
    # Shell completions added by nix/home/profiles/completions.nix (nix,
    # home-manager, and the hm-* wrappers); chezmoi never managed them.
    if rel.startswith((".config/fish/completions/", ".local/share/bash-completion/completions/")):
        return True
    if rel in {
        ".local/share/zsh/completions/_nix",
        ".local/share/zsh/completions/_home-manager",
        ".local/share/zsh/completions/_hm-tools",
    }:
        return True
    if rel in {
        # Home Manager bookkeeping and integration files it generates for
        # itself (XDG placeholders, systemd user environment and tray target,
        # font registration). They carry no user configuration from chezmoi.
        ".cache/.keep",
        ".local/share/.keep",
        ".local/state/.keep",
        ".config/environment.d/10-home-manager.conf",
        ".config/fontconfig/conf.d/10-hm-fonts.conf",
        ".config/fontconfig/conf.d/52-hm-default-fonts.conf",
        # programs.direnv with nix-direnv enabled.
        ".config/direnv/lib/hm-nix-direnv.sh",
        ".config/systemd/user/tray.target",
        "Library/Fonts/.home-manager-fonts-version",
    }:
        return True
    if rel in {
        ".config/nvim/.luarc.json",
        ".config/nvim/.neoconf.json",
        ".config/qtile/modules/hooks/__init__.py",
    }:
        # Valid config/package files in git that chezmoi silently skips without
        # `dot_` or `empty_` prefixes; Home Manager intentionally preserves them.
        return True
    if not PROFILES[profile]["is_server"] and rel == ".config/ghostty/config":
        return True
    if rel == ".config/qtile/github_token":
        return True
    if rel in {
        ".config/zsh/env/secrets.zsh",
        ".config/zsh/nix/plugins.zsh",
        ".config/zsh/nix/hooks-init.zsh",
    }:
        return True
    if profile == "macbook" and rel in {
        "Library/LaunchAgents/local.splash.qwen4.plist",
        "Library/LaunchAgents/local.splash.qwen36.plist",
        "Library/LaunchAgents/local.calibre-books-sync.plist",
        "Library/LaunchAgents/local.t3-aslan-tunnel.plist",
        "Library/LaunchAgents/local.t3-lenovo-tunnel.plist",
        "Library/LaunchAgents/local.quota-watch-http.plist",
        "models/local-models.json",
    }:
        return True
    if profile in {"aslan", "lenovo", "hp"} and rel in {
        ".config/systemd/user/quota-watch-http.service",
        ".config/systemd/user/default.target.wants/quota-watch-http.service",
    }:
        return True
    if profile in {"aslan", "lenovo"} and rel in {
        ".local/bin/t3",
        ".local/bin/worker-env",
        ".local/bin/worker-ready",
    }:
        return True
    if profile == "aslan" and rel in {
        ".config/notify/config.local.env",
        ".config/systemd/user/t3-serve.service",
        ".config/systemd/user/default.target.wants/t3-serve.service",
    }:
        return True
    if profile == "cloudtop" and rel == ".config/zsh/env/secrets.local.zsh":
        return True
    return profile == "lenovo" and rel in {
        ".config/transmission-daemon/settings.json",
        ".config/systemd/user/transmission.service",
        ".config/systemd/user/qtile-vnc.service",
        ".config/systemd/user/qtile-vnc-keyboard.service",
        ".config/systemd/user/qtile-vnc-server.service",
    }


def _git_source_is_executable(repo: Path, rel: str) -> bool:
    """Return True if a `.config/...` or `.agents/...` destination is executable in git source."""
    if rel.startswith(".config/"):
        source_path = repo / "dot_config" / rel.removeprefix(".config/")
    elif rel.startswith(".agents/"):
        source_path = repo / "dot_agents" / rel.removeprefix(".agents/")
    else:
        return False
    return source_path.is_file() and _is_executable(source_path)


def _is_executable(path: Path) -> bool:
    st = os.stat(path)
    return bool(st.st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))


def _load_hm_secrets_module(repo: Path):
    script = repo / "nix/scripts/check-hm-secrets.py"
    if not script.is_file():
        script = Path(__file__).resolve().parent / "check-hm-secrets.py"
    spec = importlib.util.spec_from_file_location("check_hm_secrets", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def compare_profile_trees(
    *,
    repo: Path,
    profile: str,
    chezmoi_dir: Path,
    hm_dir: Path,
    home_dir: str | None = None,
) -> list[str]:
    """Compare legacy chezmoi tree against a Home Manager tree; return errors."""
    errors: list[str] = []
    hm_secrets = _load_hm_secrets_module(repo)

    chezmoi_all = _walk_tree(chezmoi_dir)
    hm_all = _walk_tree(hm_dir)

    expected_hm = {
        rel
        for rel in chezmoi_all
        if not _is_still_chezmoi_owned(rel, profile)
        and not _is_intentionally_omitted_from_hm(rel, profile)
    }
    comparable_hm = {rel for rel in hm_all if not _is_optional_nix_only(rel, profile)}

    missing_in_hm = sorted(expected_hm - comparable_hm)
    extra_in_hm = sorted(comparable_hm - expected_hm)
    if missing_in_hm:
        errors.append(
            f"[{profile}] Missing in Home Manager ({len(missing_in_hm)}): {missing_in_hm}"
        )
    if extra_in_hm:
        errors.append(
            f"[{profile}] Unexpected in Home Manager ({len(extra_in_hm)}): {extra_in_hm}"
        )

    shared = sorted(expected_hm & comparable_hm)

    for rel in shared:
        c_path = chezmoi_dir / rel
        h_path = hm_dir / rel

        if rel in OUT_OF_STORE_SYMLINK_PATHS:
            if not c_path.is_symlink() or not h_path.is_symlink():
                errors.append(
                    f"[{profile}] {rel}: expected symlinks (chezmoi={c_path.is_symlink()}, hm={h_path.is_symlink()})"
                )
                continue
            c_target = os.readlink(c_path)
            h_target = os.readlink(h_path)
            # In a real activation package, mkOutOfStoreSymlink is a link to a
            # store symlink that in turn points at the out-of-store path.
            if h_target.startswith("/nix/store/") and os.path.islink(h_target):
                h_target = os.readlink(h_target)
            if c_target != h_target:
                errors.append(
                    f"[{profile}] {rel}: symlink target mismatch: chezmoi={c_target!r} vs hm={h_target!r}"
                )
            continue

        c_exec = _is_executable(c_path)
        h_exec = _is_executable(h_path)
        if c_exec != h_exec and not (h_exec and _git_source_is_executable(repo, rel)):
            # Chezmoi strips +x on source files unless prefixed executable_;
            # Home Manager intentionally preserves git's +x mode on those scripts.
            errors.append(
                f"[{profile}] {rel}: executable bit mismatch (chezmoi={c_exec}, hm={h_exec})"
            )

        if rel in JSON_PARITY_PATHS:
            c_json = json.loads(c_path.read_text())
            h_json = json.loads(h_path.read_text())
            if c_json != h_json:
                errors.append(
                    f"[{profile}] {rel}: JSON mismatch:\n"
                    f"  chezmoi={json.dumps(c_json, sort_keys=True)}\n"
                    f"  hm     ={json.dumps(h_json, sort_keys=True)}"
                )
            continue

        if rel == ".config/qtile/json/settings.json":
            c_json = json.loads(c_path.read_text())
            h_json = json.loads(h_path.read_text())
            if isinstance(h_json, dict):
                errors.extend(hm_secrets.check_qtile_settings_secrets(profile, h_json))
            else:
                errors.append(f"[{profile}] {rel}: expected JSON object in HM settings.json")
            if isinstance(c_json, dict) and isinstance(h_json, dict):
                c_json["openweather_api_key"] = ""
                if c_json != h_json:
                    mismatched_keys = sorted(
                        key
                        for key in set(c_json) | set(h_json)
                        if (key in c_json) != (key in h_json)
                        or c_json.get(key) != h_json.get(key)
                    )
                    errors.append(
                        f"[{profile}] {rel}: Qtile settings.json mismatch on field(s): "
                        + ", ".join(mismatched_keys)
                    )
            elif c_json != h_json:
                errors.append(f"[{profile}] {rel}: Qtile settings.json type mismatch")
            continue

        if rel == ".config/zsh/env/vars.zsh":
            c_filtered = "\n".join(
                line
                for line in c_path.read_text().split("\n")
                if not line.startswith(ZSH_SECRET_EXPORT_PREFIXES)
            )
            expected_vars = c_filtered + "\n" + ZSH_SECRETS_LOADER
            h_text = h_path.read_text()
            if h_text != expected_vars:
                errors.append(f"[{profile}] {rel}: vars.zsh content mismatch after secret split")
            errors.extend(hm_secrets.check_zsh_vars_secrets(profile, h_text))
            continue

        c_bytes = c_path.read_bytes()
        h_bytes = h_path.read_bytes()
        if c_bytes != h_bytes:
            errors.append(
                f"[{profile}] {rel}: byte-for-byte content mismatch "
                f"(chezmoi={len(c_bytes)}B vs hm={len(h_bytes)}B)"
            )

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--profile", choices=sorted(PROFILES), required=True)
    parser.add_argument("--hm-files", type=Path, required=True)
    parser.add_argument("--home-dir", default=None)
    parser.add_argument("--chezmoi", default="chezmoi")
    args = parser.parse_args(argv)

    with tempfile.TemporaryDirectory() as td:
        chezmoi_dest = Path(td) / "chezmoi"
        run_chezmoi_apply_legacy(
            args.repo,
            args.profile,
            chezmoi_dest,
            home_dir=args.home_dir,
            chezmoi_bin=args.chezmoi,
        )
        errors = compare_profile_trees(
            repo=args.repo,
            profile=args.profile,
            chezmoi_dir=chezmoi_dest,
            hm_dir=args.hm_files,
            home_dir=args.home_dir,
        )

    active_managed = list_active_chezmoi_managed(
        args.repo,
        args.profile,
        home_dir=args.home_dir,
        chezmoi_bin=args.chezmoi,
    )
    active_dirs = list_active_chezmoi_managed(
        args.repo,
        args.profile,
        home_dir=args.home_dir,
        chezmoi_bin=args.chezmoi,
        include="dirs",
    )
    hm_all = _walk_tree(args.hm_files)
    overlap = sorted(active_managed & hm_all)
    if overlap:
        errors.append(
            f"[{args.profile}] Dual-owned by both active chezmoi and Home Manager: {overlap}"
        )
    if active_dirs:
        errors.append(
            f"[{args.profile}] Active chezmoi still manages directories (risks chmod/ACL clobber): {sorted(active_dirs)}"
        )

    if errors:
        for err in errors:
            print(f"FAIL: {err}", file=sys.stderr)
        return 1

    print(
        f"PASS: [{args.profile}] {len(hm_all)} Home Manager files match legacy chezmoi with 0 collisions"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
