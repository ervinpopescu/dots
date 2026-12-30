#!/usr/bin/env python3
"""Verify Home Manager secret boundaries without depending on chezmoi.

Checks that built `activationPackage/home-files` trees never leak runtime or
sops-nix secrets into `/nix/store`:
1. `.config/zsh/env/vars.zsh` omits secret exports/identifiers and sources the
   runtime/sops-nix loader files.
2. `.config/qtile/json/settings.json` (on desktop Linux profiles) keeps
   `openweather_api_key` empty (`""`).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ZSH_SECRET_EXPORT_PREFIXES = (
    "export OPENSUBTITLES_USERNAME=",
    "export OPENSUBTITLES_PASSWORD=",
    "export OPENSUBTITLES_API_KEY=",
    "export TSTRUCT_TOKEN=",
    "export OPENWEATHER_API_KEY=",
    "export FACT_TABLE=",
)

FORBIDDEN_ZSH_SECRET_IDENTIFIERS = (
    "OPENSUBTITLES_USERNAME",
    "OPENSUBTITLES_PASSWORD",
    "OPENSUBTITLES_API_KEY",
    "TSTRUCT_TOKEN",
    "OPENWEATHER_API_KEY",
    "FACT_TABLE",
    "TEST_OPENWEATHER_KEY",
    "TEST_OPENSUBTITLES_KEY",
    "TEST_TSTRUCT_TOKEN",
    "TEST_FACT_TABLE",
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


def check_zsh_vars_secrets(profile: str, vars_text: str) -> list[str]:
    """Verify HM vars.zsh has no leaked secrets and includes the secrets loader."""
    rel = ".config/zsh/env/vars.zsh"
    errors: list[str] = []
    if ZSH_SECRETS_LOADER not in vars_text:
        errors.append(f"[{profile}] {rel}: missing runtime/sops-nix secrets loader block")
    for line in vars_text.splitlines():
        if line.startswith(ZSH_SECRET_EXPORT_PREFIXES):
            errors.append(f"[{profile}] {rel}: secret export line leaked into HM vars.zsh")
            break
    for forbidden in FORBIDDEN_ZSH_SECRET_IDENTIFIERS:
        if forbidden in vars_text:
            errors.append(
                f"[{profile}] {rel}: secret identifier {forbidden!r} leaked into HM vars.zsh"
            )
    return errors


def check_qtile_settings_secrets(profile: str, settings_data: dict[str, object]) -> list[str]:
    """Verify HM Qtile settings.json keeps openweather_api_key empty."""
    rel = ".config/qtile/json/settings.json"
    if settings_data.get("openweather_api_key") != "":
        return [f"[{profile}] {rel}: expected empty openweather_api_key in HM settings.json"]
    return []


def check_profile_secrets(
    *, profile: str, hm_dir: Path, require_qtile_settings: bool = False
) -> list[str]:
    """Check all secret boundaries in a built Home Manager home-files tree."""
    errors: list[str] = []

    vars_path = hm_dir / ".config/zsh/env/vars.zsh"
    if not vars_path.is_file():
        errors.append(f"[{profile}] .config/zsh/env/vars.zsh: missing from HM home-files")
    else:
        errors.extend(check_zsh_vars_secrets(profile, vars_path.read_text()))

    qtile_settings_path = hm_dir / ".config/qtile/json/settings.json"
    if qtile_settings_path.is_file():
        try:
            qtile_data = json.loads(qtile_settings_path.read_text())
        except json.JSONDecodeError as exc:
            errors.append(f"[{profile}] .config/qtile/json/settings.json: invalid JSON ({exc})")
        else:
            if not isinstance(qtile_data, dict):
                errors.append(
                    f"[{profile}] .config/qtile/json/settings.json: expected JSON object"
                )
            else:
                errors.extend(check_qtile_settings_secrets(profile, qtile_data))
    elif require_qtile_settings:
        errors.append(
            f"[{profile}] .config/qtile/json/settings.json: missing from desktop Linux HM home-files"
        )

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--hm-files", type=Path, required=True)
    parser.add_argument(
        "--require-qtile-settings",
        action="store_true",
        help="Fail if .config/qtile/json/settings.json is absent from HM home-files",
    )
    args = parser.parse_args(argv)
    if not args.profile.strip():
        parser.error("--profile must be non-empty")

    errors = check_profile_secrets(
        profile=args.profile,
        hm_dir=args.hm_files,
        require_qtile_settings=args.require_qtile_settings,
    )
    if errors:
        for err in errors:
            print(f"FAIL: {err}", file=sys.stderr)
        return 1

    print(f"PASS: [{args.profile}] Home Manager secret boundaries verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
