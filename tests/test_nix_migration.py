from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from shlex import quote as shlex_quote
from shlex import split as shlex_split

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_parity_module():
    path = REPO_ROOT / "nix/scripts/check-chezmoi-parity.py"
    spec = importlib.util.spec_from_file_location("check_chezmoi_parity", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


parity = _load_parity_module()


def render_template(
    text: str,
    *,
    conditions: dict[str, bool],
    values: dict[str, str] | None = None,
) -> str:
    """Exact Python mirror of nix/lib/template.nix:renderTemplate."""
    values = values or {}
    open_parts = text.split("{{")
    raw_pairs: list[tuple[str, bool, bool, str]] = []
    for part in open_parts[1:]:
        close_parts = part.split("}}")
        assert len(close_parts) >= 2, f"Unclosed template tag in {part!r}"
        tag_raw = close_parts[0]
        after = "}}".join(close_parts[1:])
        trim_left = tag_raw.startswith("-")
        trim_right = tag_raw.endswith("-")
        body = tag_raw[1:] if trim_left else tag_raw
        body = body[:-1] if trim_right else body
        raw_pairs.append((body.strip(" \t\r\n"), trim_left, trim_right, after))

    first_text = open_parts[0]
    if raw_pairs and raw_pairs[0][1]:
        first_text = first_text.rstrip(" \t\r\n")

    trimmed_pairs: list[tuple[str, str]] = []
    for idx, (body, _trim_left, trim_right, after) in enumerate(raw_pairs):
        next_trim_left = idx + 1 < len(raw_pairs) and raw_pairs[idx + 1][1]
        after_trimmed = after.lstrip(" \t\r\n") if trim_right else after
        if next_trim_left:
            after_trimmed = after_trimmed.rstrip(" \t\r\n")
        trimmed_pairs.append((body, after_trimmed))

    out = [first_text]
    stack: list[dict[str, bool]] = []
    for body, after in trimmed_pairs:
        parent_active = not stack or stack[0]["active"]
        if body.startswith("if "):
            expr = body[3:].strip(" \t\r\n")
            if parent_active:
                assert expr in conditions, f"Unknown condition {expr!r}"
                cond = conditions[expr]
            else:
                cond = False
            stack.insert(
                0,
                {
                    "parentActive": parent_active,
                    "matched": cond,
                    "active": parent_active and cond,
                },
            )
        elif body.startswith("else if "):
            assert stack, "Unexpected else if without if"
            top = stack.pop(0)
            expr = body[8:].strip(" \t\r\n")
            if top["parentActive"] and not top["matched"]:
                assert expr in conditions, f"Unknown condition {expr!r}"
                cond = conditions[expr]
            else:
                cond = False
            stack.insert(
                0,
                {
                    "parentActive": top["parentActive"],
                    "matched": top["matched"] or cond,
                    "active": top["parentActive"] and not top["matched"] and cond,
                },
            )
        elif body == "else":
            assert stack, "Unexpected else without if"
            top = stack.pop(0)
            stack.insert(
                0,
                {
                    "parentActive": top["parentActive"],
                    "matched": True,
                    "active": top["parentActive"] and not top["matched"],
                },
            )
        elif body == "end":
            assert stack, "Unexpected end without if"
            stack.pop(0)
        else:
            if parent_active:
                assert body in values, f"Unknown value tag {body!r}"
                out.append(values[body])

        after_active = not stack or stack[0]["active"]
        if after_active:
            out.append(after)

    assert not stack, f"Unclosed template blocks: {stack}"
    return "".join(out)


# ---------------------------------------------------------------------------
# Lightweight Nix expression parser for evaluating pure data structures
# directly from nix/home/profiles/*.nix without requiring the Nix CLI.
# ---------------------------------------------------------------------------


class _NixDataParser:
    """Evaluate the pure data subset of Nix used in agents.nix / legacy-static.nix."""

    def __init__(self, source: str, env: dict[str, object]) -> None:
        self.tokens = self._tokenize(source)
        self.pos = 0
        self.env = env

    @staticmethod
    def _tokenize(src: str) -> list[tuple[str, str]]:
        tokens: list[tuple[str, str]] = []
        i, n = 0, len(src)
        while i < n:
            ch = src[i]
            if ch in " \t\r\n":
                i += 1
            elif ch == "#":
                while i < n and src[i] != "\n":
                    i += 1
            elif src[i : i + 2] in ("//", "++", "==", "!="):
                tokens.append(("OP", src[i : i + 2]))
                i += 2
            elif ch in "{}[]();=.!":
                tokens.append(("SYM", ch))
                i += 1
            elif ch == '"':
                i += 1
                buf: list[str] = []
                while i < n and src[i] != '"':
                    if src[i] == "\\" and i + 1 < n:
                        esc = src[i + 1]
                        buf.append({"n": "\n", "t": "\t", "r": "\r"}.get(esc, esc))
                        i += 2
                    else:
                        buf.append(src[i])
                        i += 1
                assert i < n and src[i] == '"', "Unclosed Nix string"
                i += 1
                tokens.append(("STR", "".join(buf)))
            elif ch.isdigit():
                start = i
                while i < n and (src[i].isdigit() or src[i] == "."):
                    i += 1
                tokens.append(("NUM", src[start:i]))
            elif ch.isalpha() or ch == "_":
                start = i
                while i < n and (src[i].isalnum() or src[i] in "_'-"):
                    i += 1
                tokens.append(("ID", src[start:i]))
            else:
                raise AssertionError(f"Unexpected Nix token char {ch!r} near {src[i:i+20]!r}")
        return tokens

    def _peek(self) -> tuple[str, str] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _eat(self, expected: str | None = None) -> tuple[str, str]:
        tok = self.tokens[self.pos]
        if expected is not None:
            assert tok[1] == expected, f"Expected {expected!r}, got {tok!r}"
        self.pos += 1
        return tok

    def parse_expr(self) -> object:
        tok = self._peek()
        if tok == ("ID", "if"):
            self._eat("if")
            cond = self.parse_expr()
            self._eat("then")
            then_val = self.parse_expr()
            self._eat("else")
            else_val = self.parse_expr()
            return then_val if cond else else_val

        left = self._parse_app()
        while self._peek() and self._peek()[0] == "OP":
            op = self._eat()[1]
            right = self._parse_app()
            if op == "//":
                assert isinstance(left, dict) and isinstance(right, dict)
                left = {**left, **right}
            elif op == "++":
                assert isinstance(left, list) and isinstance(right, list)
                left = [*left, *right]
            elif op == "==":
                left = left == right
            elif op == "!=":
                left = left != right
        return left

    def _parse_app(self) -> object:
        # Handle lib.optionalAttrs / lib.optionals / builtins.toJSON
        if self._peek() == ("ID", "lib"):
            save = self.pos
            self._eat("lib")
            if self._peek() == ("SYM", "."):
                self._eat(".")
                fn = self._eat()[1]
                if fn == "optionalAttrs":
                    cond = self._parse_atom()
                    attrs = self._parse_atom()
                    assert isinstance(attrs, dict)
                    return attrs if cond else {}
                if fn == "optionals":
                    cond = self._parse_atom()
                    items = self._parse_atom()
                    assert isinstance(items, list)
                    return items if cond else []
            self.pos = save
        return self._parse_atom()

    def _parse_atom(self) -> object:
        tok = self._peek()
        assert tok is not None
        kind, val = tok
        if tok == ("SYM", "!"):
            self._eat("!")
            return not self._parse_atom()
        if tok == ("SYM", "("):
            self._eat("(")
            inner = self.parse_expr()
            self._eat(")")
            return inner
        if tok == ("SYM", "{"):
            return self._parse_attrset()
        if tok == ("SYM", "["):
            return self._parse_list()
        if kind == "STR":
            self._eat()
            return val.replace("${config.home.homeDirectory}", str(self.env["homeDir"]))
        if kind == "NUM":
            self._eat()
            return float(val) if "." in val else int(val)
        if kind == "ID":
            self._eat()
            if val == "true":
                return True
            if val == "false":
                return False
            if val == "null":
                return None
            assert val in self.env, f"Unknown Nix identifier {val!r}"
            return self.env[val]
        raise AssertionError(f"Unexpected Nix atom {tok!r}")

    def _parse_list(self) -> list[object]:
        self._eat("[")
        items: list[object] = []
        while self._peek() != ("SYM", "]"):
            items.append(self._parse_atom())
        self._eat("]")
        return items

    def _parse_attrset(self) -> dict[str, object]:
        self._eat("{")
        result: dict[str, object] = {}
        while self._peek() != ("SYM", "}"):
            path: list[str] = []
            while True:
                tok = self._eat()
                assert tok[0] in ("ID", "STR"), f"Unexpected attr key {tok!r}"
                path.append(tok[1])
                if self._peek() == ("SYM", "."):
                    self._eat(".")
                else:
                    break
            self._eat("=")
            val = self.parse_expr()
            self._eat(";")
            cur = result
            for key in path[:-1]:
                cur = cur.setdefault(key, {})  # type: ignore[assignment]
                assert isinstance(cur, dict)
            cur[path[-1]] = val
        self._eat("}")
        return result


def _extract_nix_binding(source: str, lhs_pattern: str) -> str:
    """Extract the RHS expression of a Nix binding ending at the matching `;`."""
    match = re.search(lhs_pattern, source)
    assert match, f"Could not find Nix binding matching {lhs_pattern!r}"
    i = match.end()
    n = len(source)
    depth = 0
    in_str = False
    while i < n:
        ch = source[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
        else:
            if ch == "#":
                while i < n and source[i] != "\n":
                    i += 1
                continue
            if ch == '"':
                in_str = True
                i += 1
                continue
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            elif ch == ";" and depth == 0:
                return source[match.end() : i]
            i += 1
    raise AssertionError(f"Unterminated Nix binding for {lhs_pattern!r}")


def _eval_nix_binding(source: str, lhs_pattern: str, env: dict[str, object]) -> object:
    rhs = _extract_nix_binding(source, lhs_pattern)

    # Inline `builtins.fromJSON (builtins.readFile <path>)` as data placeholders.
    def _json_placeholder(match: re.Match[str]) -> str:
        name = f"json_data_{len(env)}"
        env[name] = json.loads((REPO_ROOT / "nix/home/profiles" / match.group(1)).read_text())
        return name

    rhs = re.sub(r"builtins\.fromJSON \(builtins\.readFile ([^\s)]+)\)", _json_placeholder, rhs)
    parser = _NixDataParser(rhs, env)
    val = parser.parse_expr()
    assert parser.pos == len(
        parser.tokens
    ), f"Unconsumed Nix tokens: {parser.tokens[parser.pos:]}"
    return val


def _write_file(dest: Path, rel: str, content: bytes | str, *, executable: bool = False) -> None:
    target = dest / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        target.write_text(content)
    else:
        target.write_bytes(content)
    target.chmod(0o755 if executable else 0o644)


def _materialize_nix_profile(profile: str, dest: Path) -> None:
    """Materialize a Home Manager home-files tree by evaluating the actual Nix modules."""
    meta = parity.PROFILES[profile]
    is_linux = bool(meta["is_linux"])
    is_arch = bool(meta["is_arch"])
    is_server = bool(meta["is_server"])
    is_macbook = bool(meta["is_macbook"])
    is_cloudtop = bool(meta["is_cloudtop"])
    is_lenovo = bool(meta["is_lenovo"])
    has_wayland = bool(meta["has_wayland"])
    has_battery = bool(meta["has_battery"])
    is_desktop_linux = is_linux and not is_server
    home_dir = str(meta["home_dir"])
    nix_env: dict[str, object] = {
        "isCloudtop": is_cloudtop,
        "isMacbook": is_macbook,
        "profile": profile,
        "homeDir": home_dir,
    }

    # --- 1. legacy-static.nix (read actual lists directly from the Nix file) ---
    legacy_src = (REPO_ROOT / "nix/home/profiles/legacy-static.nix").read_text()
    module_managed = set(_eval_nix_binding(legacy_src, r"moduleManagedConfigEntries\s*=\s*", nix_env))  # type: ignore[arg-type]
    desktop_configs = set(_eval_nix_binding(legacy_src, r"desktopConfigEntries\s*=\s*", nix_env))  # type: ignore[arg-type]
    desktop_bins = set(_eval_nix_binding(legacy_src, r"desktopBinEntries\s*=\s*", nix_env))  # type: ignore[arg-type]
    server_bins = set(_eval_nix_binding(legacy_src, r"serverBinEntries\s*=\s*", nix_env))  # type: ignore[arg-type]
    macbook_configs = set(_eval_nix_binding(legacy_src, r"macbookConfigEntries\s*=\s*", nix_env))  # type: ignore[arg-type]
    macbook_bins = set(_eval_nix_binding(legacy_src, r"macbookBinEntries\s*=\s*", nix_env))  # type: ignore[arg-type]

    runtime_paths = {
        "nvim/lua/plugins/colorscheme.lua",
        "VSCodium/User/settings.json",
        "karabiner/karabiner.json",
        "qtile/firefox_themes/firefox_theme.json",
        "qtile/json/config.json",
    }

    for entry in sorted((REPO_ROOT / "dot_config").iterdir()):
        name = entry.name
        enabled = (
            not name.endswith(".tmpl")
            and name not in module_managed
            and (name != "conky" or (is_desktop_linux and not is_cloudtop))
            and (name != "lf" or is_linux)
            and (name != "npm" or is_macbook)
            and (name != "systemd" or is_server)
            and (name != "vim" or is_macbook)
            and (is_macbook or name not in macbook_configs)
            and (is_desktop_linux or name not in desktop_configs)
        )
        if not enabled:
            continue
        if entry.is_file():
            _write_file(
                dest,
                f".config/{name}",
                entry.read_bytes(),
                executable=os.access(entry, os.X_OK),
            )
        elif entry.is_dir():
            for child in sorted(entry.rglob("*")):
                if not child.is_file():
                    continue
                rel_in_cfg = str(child.relative_to(REPO_ROOT / "dot_config"))
                if (
                    rel_in_cfg in runtime_paths
                    or child.name.startswith("executable_")
                    or child.name.endswith(".tmpl")
                    or child.name.startswith("encrypted_")
                    or child.name.endswith(".log")
                    or child.name == ".gitignore"
                    or child.name == "focus_history.json"
                    or "__pycache__" in child.parts
                ):
                    continue
                _write_file(
                    dest,
                    f".config/{rel_in_cfg}",
                    child.read_bytes(),
                    executable=os.access(child, os.X_OK),
                )

    if is_linux:
        _write_file(
            dest,
            ".config/lf/cleaner",
            (REPO_ROOT / "dot_config/lf/executable_cleaner").read_bytes(),
            executable=True,
        )
        _write_file(
            dest,
            ".config/lf/scope",
            (REPO_ROOT / "dot_config/lf/executable_scope").read_bytes(),
            executable=True,
        )

    # bin/ scripts (matching legacy-static.nix + rendered-bin.nix)
    rendered_volctl = render_template(
        (REPO_ROOT / "bin/executable_volctl.sh.tmpl").read_text(),
        conditions={".is_macbook": is_macbook},
    )
    rendered_bins = {
        "executable_volctl.sh.tmpl": rendered_volctl,
    }

    for entry in sorted((REPO_ROOT / "bin").iterdir()):
        name = entry.name
        if not name.startswith("executable_"):
            continue
        target = name.removeprefix("executable_").removesuffix(".tmpl")
        enabled = (
            (is_server or target not in server_bins)
            and (target != "battery-notification.py" or is_lenovo)
            and (target != "dismiss-keychain-prompts" or is_macbook)
            and (target != "calibre-books-sync" or is_macbook)
            and (is_macbook or target not in macbook_bins)
            and (target != "lfub" or is_linux)
            and (target != "send_cmd_tmux.py" or is_cloudtop)
            and (is_desktop_linux or target not in desktop_bins)
        )
        if not enabled:
            continue
        content = rendered_bins[name] if name in rendered_bins else entry.read_bytes()
        _write_file(dest, f"bin/{target}", content, executable=True)

    # ssh, .jq, zsh completions from legacy-static.nix
    _write_file(dest, ".ssh/config", (REPO_ROOT / "private_dot_ssh/config").read_bytes())
    _write_file(
        dest,
        ".ssh/config.d/archnet",
        (REPO_ROOT / "private_dot_ssh/config.d/archnet").read_bytes(),
    )
    _write_file(
        dest,
        ".ssh/config.d/lenovo",
        (REPO_ROOT / "private_dot_ssh/config.d/lenovo").read_bytes(),
    )
    if is_macbook:
        _write_file(
            dest,
            "models/presets.ini",
            (REPO_ROOT / "models/presets.ini.tmpl")
            .read_text()
            .replace("{{ .chezmoi.homeDir }}", home_dir),
        )
        for plist in sorted((REPO_ROOT / "Library/LaunchAgents").iterdir()):
            _write_file(
                dest,
                f"Library/LaunchAgents/{plist.name.removesuffix('.tmpl')}",
                plist.read_text().replace("{{ .chezmoi.homeDir }}", home_dir),
            )
    if not is_server:
        _write_file(
            dest,
            ".ssh/config.d/hetzner",
            (REPO_ROOT / "private_dot_ssh/config.d/hetzner").read_bytes(),
        )
    _write_file(dest, ".jq", (REPO_ROOT / "dot_jq").read_bytes())
    for comp in sorted((REPO_ROOT / "private_dot_local/private_share/zsh/completions").iterdir()):
        if comp.is_file():
            _write_file(
                dest,
                f".local/share/zsh/completions/{comp.name}",
                comp.read_bytes(),
                executable=os.access(comp, os.X_OK),
            )

    # --- 2. agents.nix (evaluate actual Nix attrsets directly from agents.nix) ---
    agents_src = (REPO_ROOT / "nix/home/profiles/agents.nix").read_text()
    pi_agent_models = _eval_nix_binding(agents_src, r"piAgentModels\s*=\s*", nix_env)

    for skill_dir in sorted((REPO_ROOT / "dot_agents/skills").iterdir()):
        if not skill_dir.is_dir():
            continue
        for child in sorted(skill_dir.rglob("*")):
            if child.is_file() and "__pycache__" not in child.parts:
                rel = child.relative_to(REPO_ROOT / "dot_agents/skills")
                _write_file(
                    dest,
                    f".agents/skills/{rel}",
                    child.read_bytes(),
                    executable=os.access(child, os.X_OK),
                )

    for ext in sorted((REPO_ROOT / "dot_pi/private_agent/extensions").iterdir()):
        if ext.is_file() and ext.name.endswith(".ts"):
            _write_file(dest, f".pi/agent/extensions/{ext.name}", ext.read_bytes())

    agents_md = render_template(
        (REPO_ROOT / "dot_agents/AGENTS.md.tmpl").read_text(),
        conditions={".is_cloudtop": False},
    )
    # Cloudtop assembles AGENTS.md at activation (decrypted private rules).
    if not is_cloudtop:
        _write_file(dest, ".agents/AGENTS.md", agents_md)
    for link_rel in (".claude/CLAUDE.md", ".codex/AGENTS.md", ".gemini/GEMINI.md"):
        link_path = dest / link_rel
        link_path.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(f"{home_dir}/.agents/AGENTS.md", link_path)
    _write_file(dest, ".codex/hooks.json", (REPO_ROOT / "dot_codex/hooks.json").read_bytes())
    if not is_cloudtop:
        _write_file(
            dest,
            ".gemini/config/hooks.json",
            (REPO_ROOT / "dot_gemini/config/hooks.json").read_bytes(),
        )
        _write_file(
            dest,
            ".gemini/config/skills.json",
            json.dumps({"entries": [{"path": f"{home_dir}/.agents/skills"}]}),
        )
    _write_file(
        dest,
        ".local/bin/quota-watch",
        (REPO_ROOT / "private_dot_local/bin/executable_quota-watch").read_bytes(),
        executable=True,
    )

    statusline_text = render_template(
        (REPO_ROOT / "dot_claude/executable_statusline.sh.tmpl").read_text(),
        conditions={
            ".is_linux": is_linux,
            "not .is_linux": not is_linux,
        },
    )
    _write_file(dest, ".claude/statusline.sh", statusline_text, executable=True)
    _write_file(dest, ".pi/agent/models.json", json.dumps(pi_agent_models))
    _write_file(
        dest,
        ".pi/agent/keybindings.json",
        (REPO_ROOT / "dot_pi/private_agent/keybindings.json").read_bytes(),
    )
    # Cloudtop assembles ~/.pi/agent/AGENTS.md at activation (decrypted private rules).
    if not is_cloudtop:
        _write_file(
            dest,
            ".pi/agent/AGENTS.md",
            render_template(
                (REPO_ROOT / "dot_pi/private_agent/AGENTS.md.tmpl").read_text(),
                conditions={
                    ".is_cloudtop": is_cloudtop,
                    "not .is_cloudtop": not is_cloudtop,
                },
                values={'includeTemplate "dot_agents/AGENTS.md.tmpl" .': agents_md},
            ),
        )
    _write_file(
        dest,
        ".pi/agent/APPEND_SYSTEM.md",
        render_template(
            (REPO_ROOT / "dot_pi/private_agent/APPEND_SYSTEM.md.tmpl").read_text(),
            conditions={".is_cloudtop": is_cloudtop, "not .is_cloudtop": not is_cloudtop},
        ),
    )

    # --- 3. dev-configs.nix ---
    _write_file(
        dest,
        ".config/git/allowed_signers",
        (REPO_ROOT / "dot_config/git/allowed_signers").read_bytes(),
    )
    _write_file(
        dest,
        ".config/herdr/plugins/config/persiyanov.reviewr/config.toml",
        (
            REPO_ROOT / "dot_config/herdr/plugins/config/persiyanov.reviewr/config.toml"
        ).read_bytes(),
    )
    _write_file(
        dest,
        ".config/git/config",
        render_template(
            (REPO_ROOT / "dot_config/git/config.tmpl").read_text(),
            conditions={".is_hetzner": is_server, ".is_cloudtop": is_cloudtop},
        ),
    )
    _write_file(
        dest,
        ".ssh/config.d/github.com",
        render_template(
            (REPO_ROOT / "private_dot_ssh/config.d/github.com.tmpl").read_text(),
            conditions={".is_hetzner": is_server, 'eq .chezmoi.os "darwin"': is_macbook},
        ),
    )
    _write_file(
        dest,
        ".config/lazygit/config.yml",
        (REPO_ROOT / "dot_config/lazygit/config.yml.tmpl")
        .read_text()
        .replace("{{ `", "")
        .replace("` }}", ""),
    )
    _write_file(
        dest,
        ".config/tmux/tmux.conf",
        render_template(
            (REPO_ROOT / "dot_config/tmux/tmux.conf.tmpl").read_text(),
            conditions={".has_battery": has_battery},
        ),
    )
    _write_file(
        dest,
        ".config/nvim/lua/plugins/conform.lua",
        render_template(
            (REPO_ROOT / "dot_config/nvim/lua/plugins/conform.lua.tmpl").read_text(),
            conditions={".is_lenovo": is_lenovo},
        ),
    )
    _write_file(
        dest,
        ".config/nvim/lua/plugins/lang.lua",
        render_template(
            (REPO_ROOT / "dot_config/nvim/lua/plugins/lang.lua.tmpl").read_text(),
            conditions={"not .is_cloudtop": not is_cloudtop},
        ),
    )
    _write_file(
        dest,
        ".config/nvim/lua/plugins/lspconfig.lua",
        render_template(
            (REPO_ROOT / "dot_config/nvim/lua/plugins/lspconfig.lua.tmpl").read_text(),
            conditions={".is_cloudtop": is_cloudtop},
        ),
    )
    _write_file(
        dest,
        ".config/nvim/lua/plugins/mason.lua",
        render_template(
            (REPO_ROOT / "dot_config/nvim/lua/plugins/mason.lua.tmpl").read_text(),
            conditions={".is_cloudtop": is_cloudtop},
        ),
    )
    _write_file(
        dest,
        ".config/pythonrc",
        render_template(
            (REPO_ROOT / "dot_config/pythonrc.tmpl").read_text(),
            conditions={"or .is_lenovo .is_hp": is_lenovo or profile == "hp"},
        ),
    )
    if is_macbook:
        _write_file(
            dest,
            ".config/herdr-nvim/config.toml",
            (REPO_ROOT / "dot_config/herdr-nvim/config.toml").read_bytes(),
        )

    # --- 4. desktop.nix ---
    if is_cloudtop:
        _write_file(
            dest,
            ".chrome-remote-desktop-session",
            (REPO_ROOT / "dot_chrome-remote-desktop-session").read_bytes(),
        )
    if not is_server:
        _write_file(
            dest,
            ".config/alacritty/alacritty.toml",
            render_template(
                (REPO_ROOT / "dot_config/alacritty/alacritty.toml.tmpl").read_text(),
                conditions={
                    'eq .chezmoi.os "darwin"': is_macbook,
                    ".is_macbook": is_macbook,
                    ".is_cloudtop": is_cloudtop,
                },
            ),
        )
    if is_desktop_linux:
        vscodium_settings = f"{home_dir}/.config/VSCodium/User/settings.json"
        for link_rel in (
            ".config/Code/User/settings.json",
            ".config/Code - OSS/User/settings.json",
        ):
            link_path = dest / link_rel
            link_path.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(vscodium_settings, link_path)
        _write_file(
            dest,
            ".config/X11/Xresources",
            render_template(
                (REPO_ROOT / "dot_config/X11/Xresources.tmpl").read_text(),
                conditions={".is_lenovo": is_lenovo},
            ),
        )
        _write_file(
            dest,
            ".config/X11/xinitrc",
            (REPO_ROOT / "dot_config/X11/executable_xinitrc").read_bytes(),
            executable=True,
        )
        _write_file(
            dest,
            ".config/nwg-launchers/nwgbar/bar.json",
            (REPO_ROOT / "dot_config/nwg-launchers/nwgbar/bar.json.tmpl")
            .read_text()
            .replace("{{ .chezmoi.homeDir }}", home_dir),
        )
        _write_file(
            dest,
            ".config/picom.conf",
            render_template(
                (REPO_ROOT / "dot_config/picom.conf.tmpl").read_text(),
                conditions={".is_cloudtop": is_cloudtop},
            ),
        )
        _write_file(
            dest,
            ".config/qtile/firefox_themes/get_firefox_theme.py",
            (
                REPO_ROOT / "dot_config/qtile/firefox_themes/executable_get_firefox_theme.py"
            ).read_bytes(),
            executable=True,
        )
        _write_file(
            dest,
            ".config/qtile/json/settings.json",
            render_template(
                (REPO_ROOT / "dot_config/qtile/json/settings.json.tmpl").read_text(),
                conditions={
                    ".is_cloudtop": is_cloudtop,
                    ".is_lenovo": is_lenovo,
                    "or .is_cloudtop .is_lenovo": is_cloudtop or is_lenovo,
                },
                values={".openweather_api_key | toJson": '""'},
            ),
        )
        _write_file(
            dest,
            ".config/qtile/modules/keys.py",
            render_template(
                (REPO_ROOT / "dot_config/qtile/modules/keys.py.tmpl").read_text(),
                conditions={
                    ".is_cloudtop": is_cloudtop,
                    "or .is_cloudtop .is_lenovo": is_cloudtop or is_lenovo,
                },
            ),
        )
        for qtile_script in ("qchanger.py", "rofi_layout.py", "set_spotify_size.py"):
            _write_file(
                dest,
                f".config/qtile/scripts/{qtile_script}",
                (REPO_ROOT / f"dot_config/qtile/scripts/executable_{qtile_script}").read_bytes(),
                executable=True,
            )
        _write_file(
            dest,
            ".config/rofi/config.rasi",
            render_template(
                (REPO_ROOT / "dot_config/rofi/config.rasi.tmpl").read_text(),
                conditions={".is_cloudtop": is_cloudtop},
            ),
        )
        _write_file(
            dest,
            ".config/rofi/wallpapers.rasi",
            render_template(
                (REPO_ROOT / "dot_config/rofi/wallpapers.rasi.tmpl").read_text(),
                conditions={".is_cloudtop": is_cloudtop},
            ),
        )
        _write_file(
            dest,
            ".config/spicetify/config-xpui.ini",
            (REPO_ROOT / "dot_config/spicetify/config-xpui.ini.tmpl")
            .read_text()
            .replace("{{ .chezmoi.homeDir }}", home_dir),
        )
    if is_desktop_linux and not is_cloudtop:
        _write_file(
            dest,
            ".config/conky/start_qtile.sh",
            (REPO_ROOT / "dot_config/conky/executable_start_qtile.sh").read_bytes(),
            executable=True,
        )

    # --- 5. zsh.nix ---
    zsh_conditions = {
        ".is_linux": is_linux,
        ".is_arch": is_arch,
        ".is_cloudtop": is_cloudtop,
        ".is_macbook": is_macbook,
        ".is_hetzner": is_server,
        ".is_server": is_server,
        ".has_wayland": has_wayland,
        "not .is_cloudtop": not is_cloudtop,
        "not .is_server": not is_server,
        "not .is_macbook": not is_macbook,
        "or .is_cloudtop .is_macbook": is_cloudtop or is_macbook,
        'eq .machine "cloudtop"': is_cloudtop,
        'ne .machine "cloudtop"': not is_cloudtop,
        'eq .chezmoi.os "darwin"': is_macbook,
        'ne .chezmoi.os "darwin"': not is_macbook,
        "and (not .is_cloudtop) (not .is_macbook)": not is_cloudtop and not is_macbook,
        'hasKey . "opensubtitles_username"': False,
    }
    zsh_values = {".fact_table": "${FACT_TABLE:-}"}

    def _rz(rel: str) -> str:
        return render_template(
            (REPO_ROOT / rel).read_text(),
            conditions=zsh_conditions,
            values=zsh_values,
        )

    _write_file(
        dest, ".config/zsh/.zshenv", (REPO_ROOT / "dot_config/zsh/dot_zshenv").read_bytes()
    )
    _write_file(dest, ".config/zsh/.zprofile", _rz("dot_config/zsh/dot_zprofile.tmpl"))
    _write_file(dest, ".config/zsh/.zshrc", _rz("dot_config/zsh/dot_zshrc.tmpl"))
    _write_file(dest, ".config/zsh/env/aliases.zsh", _rz("dot_config/zsh/env/aliases.zsh.tmpl"))
    _write_file(
        dest,
        ".config/zsh/env/bookmarks.zsh",
        (REPO_ROOT / "dot_config/zsh/env/bookmarks.zsh").read_bytes(),
    )
    _write_file(
        dest, ".config/zsh/env/functions.zsh", _rz("dot_config/zsh/env/functions.zsh.tmpl")
    )
    _write_file(dest, ".config/zsh/env/path.zsh", _rz("dot_config/zsh/env/path.zsh.tmpl"))
    vars_raw = (REPO_ROOT / "dot_config/zsh/env/vars.zsh.tmpl").read_text()
    vars_filtered = "\n".join(
        line
        for line in vars_raw.split("\n")
        if not line.startswith(
            (
                "export OPENSUBTITLES_API_KEY=",
                "export TSTRUCT_TOKEN=",
                "export OPENWEATHER_API_KEY=",
                "export FACT_TABLE=",
            )
        )
    )
    _write_file(
        dest,
        ".config/zsh/env/vars.zsh",
        render_template(vars_filtered, conditions=zsh_conditions, values=zsh_values)
        + "\n"
        + parity.ZSH_SECRETS_LOADER,
    )
    _write_file(
        dest,
        ".config/zsh/files/abbreviations",
        _rz("dot_config/zsh/files/private_abbreviations.tmpl"),
    )
    _write_file(dest, ".config/zsh/files/bookmarks", _rz("dot_config/zsh/files/bookmarks.tmpl"))
    if is_arch:
        _write_file(
            dest,
            ".config/zsh/rc/command_not_found_handler.zsh",
            _rz("dot_config/zsh/rc/command_not_found_handler.zsh.tmpl"),
        )
    _write_file(
        dest, ".config/zsh/rc/completions.zsh", _rz("dot_config/zsh/rc/completions.zsh.tmpl")
    )
    _write_file(
        dest, ".config/zsh/rc/hooks.zsh", (REPO_ROOT / "dot_config/zsh/rc/hooks.zsh").read_bytes()
    )
    _write_file(dest, ".config/zsh/rc/keys.zsh", _rz("dot_config/zsh/rc/keys.zsh.tmpl"))
    _write_file(dest, ".config/zsh/rc/misc.zsh", _rz("dot_config/zsh/rc/misc.zsh.tmpl"))
    _write_file(dest, ".config/zsh/rc/opts.zsh", _rz("dot_config/zsh/rc/opts.zsh.tmpl"))
    _write_file(dest, ".config/zsh/rc/prompt.zsh", _rz("dot_config/zsh/rc/prompt.zsh.tmpl"))

    # --- 6. aslan.nix ---
    if is_server:
        _write_file(
            dest,
            ".config/notify/config.env",
            render_template(
                (REPO_ROOT / "dot_config/private_notify/config.env.tmpl").read_text(),
                conditions={'hasKey . "email"': False},
                values={".chezmoi.hostname": "aslan"},
            ),
        )


# ---------------------------------------------------------------------------
# Regression tests: old chezmoi migration vs new Nix / Home Manager migration
# ---------------------------------------------------------------------------


PRE_MIGRATION_MAIN_COMMIT = "c6aa6733b4a8bfcab6bbff77c04f523df288ef35"


def test_legacy_chezmoiignore_matches_main_baseline() -> None:
    """Keep the legacy pre-handoff ignore baseline locked to the pre-migration commit
    (not floating `merge-base HEAD main`, which shifts once this PR merges)."""
    legacy_lines = {
        line.strip() for line in parity.LEGACY_CHEZMOIIGNORE.splitlines() if line.strip()
    }
    nix_only_ignores = {
        "flake.nix",
        "flake.lock",
        "justfile",
        ".sops.yaml",
        "nix/**",
        "secrets/**",
    }
    # Macbook-only, non-cloudtop, and Linux-desktop-only files added after the baseline commit.
    post_baseline_ignores = {
        ".config/flashspace/**",
        ".config/herdr-nvim/**",
        ".config/karabiner/**",
        ".gemini/config/hooks.json",
        ".gemini/config/skills.json",
        "Library/**",
        "models/**",
        "bin/gen-image",
        "bin/llm",
        "bin/change_wallpaper.sh",
        "bin/calibre-books-sync",
        "bin/dw-playground.sh",
        "bin/network-text.sh",
        "bin/search_phone.sh",
        "bin/teriyaki.sh",
        "bin/transmission-open",
        "bin/update-qtile.py",
        "bin/volleyball.py",
    }
    removed_post_baseline_ignores = {
        "bin/retire-solux-service.sh",
        ".agents/skills/author-swarm",
        ".agents/skills/author-swarm/**",
        ".agents/skills/ship-swarm",
        ".agents/skills/ship-swarm/**",
    }
    assert nix_only_ignores <= legacy_lines
    has_commit = subprocess.run(
        [
            "git",
            "-C",
            str(REPO_ROOT),
            "cat-file",
            "-e",
            f"{PRE_MIGRATION_MAIN_COMMIT}^{{commit}}",
        ],
        capture_output=True,
        check=False,
    )
    if has_commit.returncode == 0:
        base_ignore = subprocess.check_output(
            ["git", "-C", str(REPO_ROOT), "show", f"{PRE_MIGRATION_MAIN_COMMIT}:.chezmoiignore"],
            text=True,
        )
        base_lines = {line.strip() for line in base_ignore.splitlines() if line.strip()}
        expected = (
            base_lines | nix_only_ignores | post_baseline_ignores
        ) - removed_post_baseline_ignores
        assert legacy_lines == expected


def test_all_nix_relative_paths_exist() -> None:
    """Every relative path literal in flake.nix and nix/**/*.nix must exist."""
    nix_files = [REPO_ROOT / "flake.nix", *sorted((REPO_ROOT / "nix").rglob("*.nix"))]
    path_pattern = re.compile(r"(?<![A-Za-z0-9_.\"/])(\.\.?(?:/[A-Za-z0-9_.+-]+)+)")
    missing: list[str] = []
    optional_paths = {
        REPO_ROOT / "secrets" / "aslan.yaml",
        REPO_ROOT / "secrets" / "lenovo.yaml",
        REPO_ROOT / "secrets" / "qtile.yaml",
        REPO_ROOT / "secrets" / "zsh.yaml",
        REPO_ROOT / "secrets" / "cloudtop.yaml",
    }
    for nix_file in nix_files:
        for line_no, raw_line in enumerate(nix_file.read_text().splitlines(), start=1):
            code = raw_line.split("#", 1)[0]
            for match in path_pattern.finditer(code):
                rel = match.group(1)
                if "${" in rel:
                    continue
                target = (nix_file.parent / rel).resolve()
                if target in optional_paths:
                    continue
                if not target.exists():
                    missing.append(
                        f"{nix_file.relative_to(REPO_ROOT)}:{line_no} -> {rel} ({target})"
                    )
    assert not missing, "Broken Nix relative paths:\n" + "\n".join(missing)


def test_nix_files_have_balanced_delimiters() -> None:
    """Check all Nix files for balanced quotes, multiline strings, and brackets."""
    nix_files = [REPO_ROOT / "flake.nix", *sorted((REPO_ROOT / "nix").rglob("*.nix"))]
    for nix_file in nix_files:
        text = nix_file.read_text()
        i, n = 0, len(text)
        stack: list[tuple[str, int]] = []
        in_str = False
        in_multiline = False
        while i < n:
            ch = text[i]
            if in_multiline:
                if text[i : i + 2] == "''":
                    if text[i : i + 3] in ("'''", "''$"):
                        i += 3
                        continue
                    if text[i : i + 3] == "''\\":
                        i += 4
                        continue
                    in_multiline = False
                    i += 2
                    continue
                i += 1
            elif in_str:
                if ch == "\\":
                    i += 2
                    continue
                if ch == '"':
                    in_str = False
                i += 1
            else:
                if ch == "#":
                    while i < n and text[i] != "\n":
                        i += 1
                    continue
                if text[i : i + 2] == "''":
                    in_multiline = True
                    i += 2
                    continue
                if ch == '"':
                    in_str = True
                    i += 1
                    continue
                if ch in "([{":
                    stack.append((ch, i))
                elif ch in ")]}":
                    assert stack, f"{nix_file}: unmatched {ch} at offset {i}"
                    top, _ = stack.pop()
                    assert {"(": ")", "[": "]", "{": "}"}[
                        top
                    ] == ch, f"{nix_file}: mismatched {top} vs {ch} at offset {i}"
                i += 1
        assert not in_str, f"{nix_file}: unclosed string"
        assert not in_multiline, f"{nix_file}: unclosed multiline string"
        assert not stack, f"{nix_file}: unclosed delimiters {stack}"


def test_t3_and_worker_commands_are_aslan_and_lenovo_nix_owned() -> None:
    for path in (
        ".local/bin/t3",
        ".local/bin/worker-env",
        ".local/bin/worker-ready",
    ):
        for profile in parity.PROFILES:
            assert parity._is_optional_nix_only(path, profile) == (profile in {"aslan", "lenovo"})


def test_t3_service_is_aslan_nix_owned() -> None:
    for path in (
        ".config/systemd/user/t3-serve.service",
        ".config/systemd/user/default.target.wants/t3-serve.service",
    ):
        for profile in parity.PROFILES:
            assert parity._is_optional_nix_only(path, profile) == (profile == "aslan")


def test_qtile_vnc_services_are_lenovo_nix_owned() -> None:
    for path in (
        ".config/systemd/user/qtile-vnc.service",
        ".config/systemd/user/qtile-vnc-keyboard.service",
        ".config/systemd/user/qtile-vnc-server.service",
    ):
        for profile in parity.PROFILES:
            assert parity._is_optional_nix_only(path, profile) == (profile == "lenovo")


@pytest.mark.parametrize(
    "label", ["local.calibre-books-sync", "local.t3-aslan-tunnel", "local.t3-lenovo-tunnel"]
)
def test_launchagent_is_macbook_nix_owned(label: str) -> None:
    generated_plist = f"Library/LaunchAgents/{label}.plist"

    assert parity._is_optional_nix_only(generated_plist, "macbook")
    assert not parity._is_optional_nix_only(generated_plist, "lenovo")


@pytest.mark.parametrize("profile", sorted(parity.PROFILES))
def test_full_profile_equivalence_with_legacy_chezmoi(profile: str) -> None:
    """End-to-end check: Nix migration produces the exact same files, permissions,
    symlinks, JSON configs, and content as legacy chezmoi, with zero dual-ownership."""
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        chezmoi_dir = td_path / "chezmoi"
        hm_dir = td_path / "hm"
        hm_dir.mkdir()

        parity.run_chezmoi_apply_legacy(REPO_ROOT, profile, chezmoi_dir)
        _materialize_nix_profile(profile, hm_dir)

        errors = parity.compare_profile_trees(
            repo=REPO_ROOT,
            profile=profile,
            chezmoi_dir=chezmoi_dir,
            hm_dir=hm_dir,
        )
        assert not errors, "\n".join(errors)

        active_chezmoi = parity.list_active_chezmoi_managed(REPO_ROOT, profile)
        assert not active_chezmoi, (
            f"[{profile}] Expected 0 remaining chezmoi-managed user files, found: "
            f"{sorted(active_chezmoi)}"
        )
        active_dirs = parity.list_active_chezmoi_managed(REPO_ROOT, profile, include="dirs")
        assert not active_dirs, (
            f"[{profile}] Expected 0 remaining chezmoi-managed directories, found: "
            f"{sorted(active_dirs)}"
        )
        hm_files = parity._walk_tree(hm_dir)
        overlap = sorted(active_chezmoi & hm_files)
        assert not overlap, f"[{profile}] Dual-owned by chezmoi and Home Manager: {overlap}"

        # Validate rendered Zsh scripts parse cleanly with zsh -n when available.
        zsh_bin = shutil.which("zsh")
        if zsh_bin:
            for zsh_file in sorted((hm_dir / ".config/zsh").rglob("*")):
                if zsh_file.is_file() and zsh_file.name.endswith(
                    (".zsh", ".zshenv", ".zprofile", ".zshrc")
                ):
                    proc = subprocess.run(
                        [zsh_bin, "-n", str(zsh_file)],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    assert (
                        proc.returncode == 0
                    ), f"[{profile}] zsh -n failed for {zsh_file.relative_to(hm_dir)}: {proc.stderr}"

        # Validate rendered statusline parses cleanly with bash -n.
        statusline = hm_dir / ".claude/statusline.sh"
        proc = subprocess.run(
            ["bash", "-n", str(statusline)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert (
            proc.returncode == 0
        ), f"[{profile}] bash -n failed for statusline.sh: {proc.stderr}"

        # Validate rendered Qtile Python modules parse cleanly.
        qtile_dir = hm_dir / ".config/qtile"
        if qtile_dir.exists():
            for py_file in sorted(qtile_dir.rglob("*.py")):
                compile(py_file.read_text(), str(py_file), "exec")


def test_cloudtop_agents_md_splice_matches_chezmoi(tmp_path: Path) -> None:
    """agents.nix splices decrypted Cloudtop rules between a prefix and suffix
    rendered around a marker; the result must equal chezmoi's rendering of
    `include "dot_agents/cloudtop.md.age" | decrypt | trim`."""
    template = (REPO_ROOT / "dot_agents/AGENTS.md.tmpl").read_text()
    include = '{{ include "dot_agents/cloudtop.md.age" | decrypt | trim }}'
    assert include in template
    marker = "@DOTS_CLOUDTOP_RULES@"
    around = render_template(
        template,
        conditions={".is_cloudtop": True},
        values={'include "dot_agents/cloudtop.md.age" | decrypt | trim': marker},
    ).split(marker)
    assert len(around) == 2
    private = "\n  ## Private rules\n\n- keep secrets out of the store\n\n"
    spliced = around[0] + private.strip() + around[1]

    src_dir = tmp_path / "dot_agents"
    src_dir.mkdir()
    src = src_dir / "AGENTS.md.tmpl"
    src.write_text(template.replace(include, "{{ " + json.dumps(private) + " | trim }}"))
    cfg = tmp_path / "chezmoi.toml"
    cfg.write_text("")
    env = dict(os.environ, HOME=str(tmp_path), XDG_CACHE_HOME=str(tmp_path / "cache"))
    rendered = subprocess.run(
        [
            "chezmoi",
            "--config",
            str(cfg),
            "--source",
            str(tmp_path),
            "--override-data",
            '{"is_cloudtop": true}',
            "execute-template",
            "--file",
            str(src),
        ],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    ).stdout
    assert spliced == rendered

    pi_template = (REPO_ROOT / "dot_pi/private_agent/AGENTS.md.tmpl").read_text()
    pi_around = render_template(
        pi_template,
        conditions={".is_cloudtop": True, "not .is_cloudtop": False},
        values={'includeTemplate "dot_agents/AGENTS.md.tmpl" .': around[0] + marker + around[1]},
    ).split(marker)
    assert len(pi_around) == 2
    pi_spliced = pi_around[0] + private.strip() + pi_around[1]
    pi_src = tmp_path / "pi_AGENTS.md.tmpl"
    pi_src.write_text(pi_template)
    pi_rendered = subprocess.run(
        [
            "chezmoi",
            "--config",
            str(cfg),
            "--source",
            str(tmp_path),
            "--override-data",
            '{"is_cloudtop": true}',
            "execute-template",
            "--file",
            str(pi_src),
        ],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    ).stdout
    assert pi_spliced == pi_rendered


def test_age_activation_trims_falls_back_and_cleans_temp_files(tmp_path: Path) -> None:
    """Exercise the real bash logic from nix/lib/age-activation.nix:
    - trailing spaces, tabs, and CR are trimmed (matching Go trim)
    - decryption failure installs fallback when target is absent, keeps existing target
    - temp files are cleaned up on both success and failure
    - agents.nix uses default mode 0600 (never 0644) for private Cloudtop rules."""
    agents_nix = (REPO_ROOT / "nix/home/profiles/agents.nix").read_text()
    cloudtop_block = agents_nix[agents_nix.index("renderCloudtopAgentRules") :]
    cloudtop_block = cloudtop_block[: cloudtop_block.index("\n    file =")]
    assert "renderCloudtopPiAgentRules" in cloudtop_block
    assert 'mode = "0644"' not in cloudtop_block

    age_nix = (REPO_ROOT / "nix/lib/age-activation.nix").read_text()
    assert "[[ -v DRY_RUN ]]" in age_nix
    assert "trap cleanup_age_tmp EXIT" in age_nix
    # Verify bash leading+trailing trim matches Go strings.TrimSpace on spaces/tabs/CR/LF.
    trim_probe = r"""
set -euo pipefail
plain=$(mktemp)
trap 'rm -f -- "$plain"' EXIT
printf ' \t\nline1\n  line2   \t \r\n\n' >"$plain"
_age_text=$(<"$plain")
_age_text=${_age_text#"${_age_text%%[![:space:]]*}"}
_age_text=${_age_text%"${_age_text##*[![:space:]]}"}
printf '%s' "$_age_text"
"""
    trimmed = subprocess.run(
        ["bash", "-c", trim_probe], check=True, capture_output=True, text=True
    ).stdout
    assert trimmed == "line1\n  line2"

    # Verify decrypt failure installs fallback when target absent and cleans temp files.
    target = tmp_path / "agents" / "AGENTS.md"
    identity = tmp_path / "key.txt"
    identity.write_text("bad-key\n")
    fallback = tmp_path / "fallback.md"
    fallback.write_text("public-base\n")
    fake_age = tmp_path / "fake-age"
    fake_age.write_text("#!/bin/bash\nexit 1\n")
    fake_age.chmod(0o755)

    snippet = f"""
set -euo pipefail
warnEcho() {{ echo "WARN: $*"; }}
(
  _age_target={shlex_quote(str(target))}
  _age_identity={shlex_quote(str(identity))}
  _age_dir=$(dirname -- "$_age_target")
  _age_plain=
  _age_out=
  cleanup_age_tmp() {{ rm -f -- "${{_age_plain:-}}" "${{_age_out:-}}"; }}
  trap cleanup_age_tmp EXIT
  mkdir -p -- "$_age_dir"
  _age_plain=$(mktemp "$_age_dir/.AGENTS.md.plain.XXXXXX")
  _age_out=$(mktemp "$_age_dir/.AGENTS.md.XXXXXX")
  if {shlex_quote(str(fake_age))} --decrypt -i "$_age_identity" /dev/null >"$_age_plain"; then
    exit 99
  else
    warnEcho "decrypt failed"
    if [[ ! -e $_age_target ]]; then
      install -m 0600 {shlex_quote(str(fallback))} "$_age_target"
    fi
  fi
)
"""
    subprocess.run(["bash", "-c", snippet], check=True, capture_output=True, text=True)
    assert target.read_text() == "public-base\n"
    assert (target.stat().st_mode & 0o777) == 0o600
    assert list(target.parent.iterdir()) == [target]


def test_cloudtop_uses_ervinadrian_and_env_home() -> None:
    flake = (REPO_ROOT / "flake.nix").read_text()
    cloudtop_section = flake[flake.index('"ervinadrian@cloudtop"') : flake.index('"ervin@hp"')]
    assert 'username = "ervinadrian";' in cloudtop_section
    assert 'builtins.getEnv "HOME"' in cloudtop_section
    assert '"/nonexistent/cloudtop-home"' in cloudtop_section
    assert '"/home/ervin"' not in cloudtop_section


COMPLETIONS_DIR = REPO_ROOT / "nix/completions"
OWN_COMPLETION_COMMANDS = ("hm-apply", "hm-plan", "hm-restore-backups", "darwin-apply")


def test_completions_module_covers_nix_and_home_manager_for_every_shell() -> None:
    module = (REPO_ROOT / "nix/home/profiles/completions.nix").read_text()
    for needle in (
        "inherit (pkgs) nix;",
        "home-manager = hmTools.homeManagerPackage;",
        '".local/share/zsh/completions/_${command}"',
        '"${package}/share/zsh/site-functions/_${command}"',
        '".local/share/bash-completion/completions/${command}"',
        '"${package}/share/bash-completion/completions/${command}"',
        '".config/fish/completions/${command}.fish"',
        '"${package}/share/fish/vendor_completions.d/${command}.fish"',
    ):
        assert needle in module, needle
    flake = (REPO_ROOT / "flake.nix").read_text()
    assert flake.count("./nix/home/profiles/completions.nix") == 2
    # zsh loads ~/.local/share/zsh/completions unconditionally on both macOS and Linux.
    completions_zsh = (REPO_ROOT / "dot_config/zsh/rc/completions.zsh.tmpl").read_text()
    assert completions_zsh.count("fpath=(~/.local/share/zsh/completions $fpath)") == 2


def test_own_completion_profiles_match_flake_outputs() -> None:
    flake = (REPO_ROOT / "flake.nix").read_text()
    outputs = set(re.findall(r'"([A-Za-z0-9_-]+@[A-Za-z0-9-]+)" = mkHome', flake))
    assert outputs
    sources = [COMPLETIONS_DIR / "_hm-tools", COMPLETIONS_DIR / "hm-tools.bash"] + [
        COMPLETIONS_DIR / "fish" / f"{c}.fish" for c in ("hm-apply", "hm-plan")
    ]
    for source in sources:
        found = set(re.findall(r"[A-Za-z0-9_-]+@[A-Za-z0-9-]+", source.read_text()))
        assert found == outputs, f"{source.name}: {sorted(found)} != {sorted(outputs)}"
    for command in OWN_COMPLETION_COMMANDS:
        assert (COMPLETIONS_DIR / "fish" / f"{command}.fish").is_file()


def test_own_bash_completion_suggests_profiles_and_flags() -> None:
    script = COMPLETIONS_DIR / "hm-tools.bash"
    probe = f"""
set -euo pipefail
source {shlex_quote(str(script))}
complete -p hm-apply hm-plan hm-restore-backups darwin-apply >/dev/null
COMP_WORDS=(hm-apply ervin@l); COMP_CWORD=1; _dots_hm_apply; echo "1:${{COMPREPLY[*]}}"
COMP_WORDS=(hm-plan ervin@lenovo --c); COMP_CWORD=2; _dots_hm_plan; echo "2:${{COMPREPLY[*]}}"
COMP_WORDS=(darwin-apply --flake ''); COMP_CWORD=2; _dots_darwin_apply; echo "3:${{COMPREPLY[*]}}"
COMP_WORDS=(hm-plan ervin@lenovo --fl); COMP_CWORD=2; _dots_hm_plan; echo "4:${{COMPREPLY[*]}}"
COMP_WORDS=(darwin-apply --sw); COMP_CWORD=1; _dots_darwin_apply; echo "5:${{COMPREPLY[*]}}"
"""
    out = subprocess.run(["bash", "-c", probe], check=True, capture_output=True, text=True).stdout
    assert "1:ervin@lenovo" in out
    assert "2:--content" in out
    assert "3:.#macbook-apple-silicon" in out
    assert "4:--flake" in out
    assert "5:--switch-generation" in out


def test_own_zsh_and_fish_completions_parse() -> None:
    zsh_comp = COMPLETIONS_DIR / "_hm-tools"
    zsh_text = zsh_comp.read_text()
    assert zsh_text.startswith("#compdef " + " ".join(OWN_COMPLETION_COMMANDS))
    # Quote .#flake targets so zsh EXTENDED_GLOB does not treat `#` as a glob operator.
    assert '(".#macbook-apple-silicon")' in zsh_text
    zsh = shutil.which("zsh")
    if zsh:
        subprocess.run([zsh, "-n", str(zsh_comp)], check=True)
        # Exercise darwin-apply under EXTENDED_GLOB (active in _main_complete) and
        # evaluate the --flake action list the same way zsh _arguments does.
        probe = f"""
setopt EXTENDED_GLOB
service=darwin-apply
_arguments() {{
  local spec action
  for spec in "$@"; do
    if [[ $spec == --flake* ]]; then
      action=${{spec##*:}}
      eval "local -a vals; vals=$action; print -rl -- \\$vals"
    fi
  done
}}
source {shlex_quote(str(zsh_comp))}
"""
        out = subprocess.run([zsh, "-f", "-c", probe], check=True, capture_output=True, text=True)
        assert ".#macbook-apple-silicon" in out.stdout.splitlines()
    fish = shutil.which("fish")
    if not fish:
        return
    for command in OWN_COMPLETION_COMMANDS:
        subprocess.run(
            [fish, "-n", str(COMPLETIONS_DIR / "fish" / f"{command}.fish")], check=True
        )
    out = subprocess.run(
        [
            fish,
            "--no-config",
            "-c",
            (
                f"source {shlex_quote(str(COMPLETIONS_DIR / 'fish' / 'hm-apply.fish'))}; "
                "complete -C 'hm-apply '"
            ),
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "ervinadrian@cloudtop" in out


def test_darwin_wires_macos_system_zshenv() -> None:
    """Ensure nix-darwin injects system/macos/etc/zshenv and declares safe macOS defaults."""
    darwin_nix = (REPO_ROOT / "nix/darwin/macbook.nix").read_text()
    assert "nix.settings.experimental-features = [" in darwin_nix
    assert '"nix-command"' in darwin_nix
    assert '"flakes"' in darwin_nix
    assert "enableGlobalCompInit = false;" in darwin_nix
    assert 'histFile = "$XDG_STATE_HOME/zsh/history";' in darwin_nix
    assert "shellInit = builtins.readFile ../../system/macos/etc/zshenv;" in darwin_nix
    assert "security.pam.services.sudo_local.touchIdAuth = false;" in darwin_nix
    assert "ApplePressAndHoldEnabled = false;" in darwin_nix
    assert "AppleShowAllExtensions = true;" in darwin_nix
    assert "InitialKeyRepeat = 15;" in darwin_nix
    assert "KeyRepeat = 2;" in darwin_nix
    assert "autohide = true;" in darwin_nix
    assert "show-recents = false;" in darwin_nix
    assert "tilesize = 46;" in darwin_nix
    assert "AppleShowAllFiles = true;" in darwin_nix
    assert 'FXPreferredViewStyle = "icnv";' in darwin_nix
    assert "ShowPathbar = true;" in darwin_nix
    assert "ShowStatusBar = false;" in darwin_nix
    assert "_FXShowPosixPathInTitle = true;" in darwin_nix
    assert 'onActivation.cleanup = "none";' in darwin_nix
    assert '"karabiner-elements"' in darwin_nix
    assert "enableKeyMapping" not in darwin_nix
    assert "keyboard =" not in darwin_nix
    zshenv_text = (REPO_ROOT / "system/macos/etc/zshenv").read_text()
    assert 'export ZDOTDIR="$HOME/.config/zsh"' in zshenv_text
    assert "XDG_RUNTIME_DIR" in zshenv_text


def test_parity_cli_handles_readonly_store_and_detects_drift() -> None:
    """Exercise check-chezmoi-parity.py CLI on a read-only source tree (simulating /nix/store)."""
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        ro_repo = td_path / "ro-source"
        shutil.copytree(
            REPO_ROOT,
            ro_repo,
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
        # Make the copied source tree read-only like /nix/store.
        for root, dirs, files in os.walk(ro_repo, topdown=False):
            root_path = Path(root)
            for name in files:
                p = root_path / name
                if not p.is_symlink():
                    os.chmod(p, os.stat(p).st_mode & ~0o222)
            for name in dirs:
                p = root_path / name
                if not p.is_symlink():
                    os.chmod(p, os.stat(p).st_mode & ~0o222)
            os.chmod(root_path, os.stat(root_path).st_mode & ~0o222)

        try:
            hm_dir = td_path / "hm-macbook"
            hm_dir.mkdir()
            _materialize_nix_profile("macbook", hm_dir)

            cli = REPO_ROOT / "nix/scripts/check-chezmoi-parity.py"
            ok = subprocess.run(
                [
                    "python3",
                    str(cli),
                    "--repo",
                    str(ro_repo),
                    "--profile",
                    "macbook",
                    "--hm-files",
                    str(hm_dir),
                    "--home-dir",
                    "/Users/ervin",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            assert ok.returncode == 0, f"CLI failed on matching tree:\n{ok.stdout}\n{ok.stderr}"
            assert "PASS: [macbook]" in ok.stdout

            # Introduce drift and verify the CLI fails loudly.
            (hm_dir / ".config/alacritty/alacritty.toml").unlink()
            bad = subprocess.run(
                [
                    "python3",
                    str(cli),
                    "--repo",
                    str(ro_repo),
                    "--profile",
                    "macbook",
                    "--hm-files",
                    str(hm_dir),
                    "--home-dir",
                    "/Users/ervin",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            assert bad.returncode == 1
            assert ".config/alacritty/alacritty.toml" in bad.stderr
        finally:
            for root, dirs, files in os.walk(ro_repo):
                root_path = Path(root)
                os.chmod(root_path, os.stat(root_path).st_mode | 0o700)
                for name in dirs:
                    p = root_path / name
                    if not p.is_symlink():
                        os.chmod(p, os.stat(p).st_mode | 0o700)
                for name in files:
                    p = root_path / name
                    if not p.is_symlink():
                        os.chmod(p, os.stat(p).st_mode | 0o200)


def test_herdr_plugin_sync_is_enabled_on_server_profiles() -> None:
    dev_configs = (REPO_ROOT / "nix/home/profiles/dev-configs.nix").read_text()
    assert "syncHerdrPlugins = lib.hm.dag.entryAfter" in dev_configs
    assert "syncHerdrPlugins = lib.mkIf (!capabilities.isServer)" not in dev_configs
    assert "lib.getExe pkgs.herdr" in dev_configs


def test_herdr_sidebar_renders_images_with_snacks_only_in_herdr(tmp_path: Path) -> None:
    root = REPO_ROOT
    nvim_config = (root / "dot_config/nvim/lua/plugins/ui.lua").read_text()
    autocmds = (root / "dot_config/nvim/lua/config/autocmds.lua").read_text()
    herdr_config = tomllib.loads((root / "dot_config/herdr-nvim/config.toml").read_text())
    legacy_static = (root / "nix/home/profiles/legacy-static.nix").read_text()
    common = (root / "nix/home/profiles/common.nix").read_text()

    assert herdr_config["sidebar"]["nvim_env"] == [
        "NVIM_APPNAME=nvim",
        "VIMINIT=",
        "SNACKS_GHOSTTY=1",
    ]
    vars_tmpl = (root / "dot_config/zsh/env/vars.zsh.tmpl").read_text()
    assert 'if has("nvim") | let $MYVIMRC = stdpath("config")."/init.lua"' in vars_tmpl
    assert 'let $MYVIMRC = $XDG_CONFIG_HOME."/vim/vimrc"' in vars_tmpl
    assert "image = { enabled = vim.env.HERDR_TAB_ID ~= nil }" in nvim_config
    assert 'pattern = "image"' in autocmds
    assert "vim.bo[ev.buf].modified = false" in autocmds

    module_managed = set(
        _eval_nix_binding(legacy_static, r"moduleManagedConfigEntries\s*=\s*", {"homeDir": ""})  # type: ignore[arg-type]
    )
    assert "herdr-nvim" in module_managed

    for profile in parity.PROFILES:
        hm_dir = tmp_path / profile
        hm_dir.mkdir()
        _materialize_nix_profile(profile, hm_dir)
        cfg_file = hm_dir / ".config/herdr-nvim/config.toml"
        if profile == "macbook":
            assert cfg_file.is_file()
        else:
            assert not (hm_dir / ".config/herdr-nvim").exists()

    macbook_pkgs_match = re.search(
        r"lib\.optionals\s+capabilities\.isMacbook\s+\[(.*?)\]",
        common,
        re.DOTALL,
    )
    assert macbook_pkgs_match and "imagemagick" in macbook_pkgs_match.group(1).split()
    non_macbook_common = common[: macbook_pkgs_match.start()] + common[macbook_pkgs_match.end() :]
    assert "imagemagick" not in non_macbook_common

    nix_bin = shutil.which("nix")
    if nix_bin:
        nix_expr = (
            "cfgs: builtins.mapAttrs (_: cfg: {"
            ' herdr = builtins.filter (k: builtins.match "herdr-nvim.*" k != null)'
            " (builtins.attrNames cfg.config.xdg.configFile);"
            ' hasImagemagick = builtins.any (p: (p.pname or p.name or "") == "imagemagick")'
            " cfg.config.home.packages;"
            " }) cfgs"
        )
        proc = subprocess.run(
            [
                nix_bin,
                "eval",
                "--impure",
                "--json",
                f"{root}#homeConfigurations",
                "--apply",
                nix_expr,
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        evaluated = json.loads(proc.stdout)
        assert evaluated["ervin@macbook-apple-silicon"] == {
            "herdr": ["herdr-nvim/config.toml"],
            "hasImagemagick": True,
        }
        for target in ("ervin@aslan", "ervin@lenovo", "ervin@hp", "ervinadrian@cloudtop"):
            assert evaluated[target] == {
                "herdr": [],
                "hasImagemagick": False,
            }


def test_seed_herdr_machines_activation_and_script(tmp_path: Path) -> None:
    """Verify dev-configs.nix seeds hetzner/pilot on non-server profiles and
    exercise nix/scripts/seed-herdr-machines.sh across all merge and safety cases."""
    dev_configs = (REPO_ROOT / "nix/home/profiles/dev-configs.nix").read_text()
    assert "lib.optionals (!capabilities.isServer)" in dev_configs
    assert 'label = "hetzner/pilot";' in dev_configs
    assert 'target = "hetzner";' in dev_configs
    assert 'session = "pilot";' in dev_configs
    assert "home = {" in dev_configs
    assert "activation = {" in dev_configs
    assert "seedHerdrMachines = lib.mkIf (herdrMachines != [ ]) (" in dev_configs
    assert "[[ -v DRY_RUN ]]" in dev_configs

    script = REPO_ROOT / "nix/scripts/seed-herdr-machines.sh"
    assert os.access(script, os.X_OK)

    seed_id = hashlib.sha256(b"herdr-machine:hetzner:pilot").hexdigest()[:32]
    assert re.fullmatch(r"[0-9a-f]{32}", seed_id)
    seed_entry = {
        "id": seed_id,
        "label": "hetzner/pilot",
        "target": "hetzner",
        "session": "pilot",
        "enabled": True,
    }
    seed_file = tmp_path / "seed.json"
    seed_file.write_text(json.dumps([seed_entry]))

    state_dir = tmp_path / "state"
    endpoints = state_dir / "herdr/client/endpoints.json"

    # 1. Dry-run on missing file creates nothing.
    dry = subprocess.run(
        [str(script), "--dry-run", str(endpoints), str(seed_file)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "Would initialize" in dry.stdout
    assert not endpoints.exists()

    # 2. Fresh initialization writes mode-0600 catalog with no temp leftovers.
    subprocess.run([str(script), str(endpoints), str(seed_file)], check=True)
    assert (endpoints.stat().st_mode & 0o777) == 0o600
    assert list(endpoints.parent.iterdir()) == [endpoints]
    assert json.loads(endpoints.read_text()) == {"version": 1, "ssh": [seed_entry]}

    # Validate generated catalog with the real herdr CLI when available.
    herdr_bin = shutil.which("herdr")
    if herdr_bin:
        env = dict(os.environ, XDG_STATE_HOME=str(state_dir))
        listed = subprocess.run(
            [herdr_bin, "machine", "list", "--json"],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        entries = json.loads(listed.stdout)
        assert len(entries) == 1
        assert entries[0]["id"] == seed_id
        assert entries[0]["label"] == "hetzner/pilot"
        assert entries[0]["target"] == "hetzner"
        assert entries[0]["session"] == "pilot"
        assert entries[0]["enabled"] is True

    # 3. Re-running is a no-op and preserves file mtime.
    mtime_before = endpoints.stat().st_mtime_ns
    subprocess.run([str(script), str(endpoints), str(seed_file)], check=True)
    assert endpoints.stat().st_mtime_ns == mtime_before

    # 4. Existing target+session entry with custom ID, label, and disabled flag is preserved.
    customized = {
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
    }
    endpoints.write_text(json.dumps(customized, indent=2) + "\n")
    os.chmod(endpoints, 0o600)
    custom_mtime = endpoints.stat().st_mtime_ns
    subprocess.run([str(script), str(endpoints), str(seed_file)], check=True)
    assert endpoints.stat().st_mtime_ns == custom_mtime
    assert json.loads(endpoints.read_text()) == customized

    # 5. Merges alongside other entries (including hetzner default session) and honors --dry-run.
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
    endpoints.write_text(json.dumps(existing, indent=2) + "\n")
    dry_merge = subprocess.run(
        [str(script), "--dry-run", str(endpoints), str(seed_file)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "Would seed" in dry_merge.stdout
    assert json.loads(endpoints.read_text()) == existing

    subprocess.run([str(script), str(endpoints), str(seed_file)], check=True)
    assert (endpoints.stat().st_mode & 0o777) == 0o600
    assert json.loads(endpoints.read_text()) == {
        "version": 1,
        "ssh": [*existing["ssh"], seed_entry],
    }

    # 6. Unsupported schema versions and invalid JSON are skipped without failing.
    for raw in ('{"version": 2, "ssh": []}\n', "not json\n"):
        endpoints.write_text(raw)
        skipped = subprocess.run(
            [str(script), str(endpoints), str(seed_file)],
            check=True,
            capture_output=True,
            text=True,
        )
        assert "skipping" in skipped.stderr
        assert endpoints.read_text() == raw

    # 7. Symlink targets are never overwritten.
    real_target = tmp_path / "real.json"
    real_target.write_text('{"version": 1, "ssh": []}\n')
    link_path = tmp_path / "link-endpoints.json"
    link_path.symlink_to(real_target)
    refused = subprocess.run(
        [str(script), str(link_path), str(seed_file)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "refusing" in refused.stderr
    assert link_path.is_symlink()
    assert real_target.read_text() == '{"version": 1, "ssh": []}\n'


def test_herdr_pi_integration_tracked_as_extension() -> None:
    """Verify dots tracks herdr-agent-state.ts directly (with herdr:busy support)
    and dev-configs.nix does not invoke herdr integration install pi to clobber it."""
    dev_configs = (REPO_ROOT / "nix/home/profiles/dev-configs.nix").read_text()
    assert "installHerdrPiIntegration" not in dev_configs
    assert not (REPO_ROOT / "nix/scripts/install-herdr-pi-integration.sh").exists()

    herdr_ext = REPO_ROOT / "dot_pi/private_agent/extensions/herdr-agent-state.ts"
    assert herdr_ext.is_file()
    content = herdr_ext.read_text()
    assert "HERDR_INTEGRATION_ID=pi" in content
    assert "HERDR_INTEGRATION_VERSION=9" in content
    assert '"herdr:busy"' in content
    assert '"herdr:blocked"' in content


def test_gemini_system_prefix_tracked_as_extension() -> None:
    """Verify dots tracks gemini-system-prefix.ts as a Pi extension."""
    gemini_ext = REPO_ROOT / "dot_pi/private_agent/extensions/gemini-system-prefix.ts"
    assert gemini_ext.is_file()
    assert "before_provider_request" in gemini_ext.read_text()


def test_context_retention_tracked_as_extension(tmp_path: Path) -> None:
    """Verify dots deploys context-retention.ts as a runnable Pi extension."""
    ext = REPO_ROOT / "dot_pi/private_agent/extensions/context-retention.ts"
    assert ext.is_file()

    hm_dir = tmp_path / "hm"
    hm_dir.mkdir()
    _materialize_nix_profile("cloudtop", hm_dir)
    deployed = hm_dir / ".pi/agent/extensions/context-retention.ts"
    assert deployed.is_file()
    assert deployed.read_bytes() == ext.read_bytes()

    node_bin = shutil.which("node")
    if node_bin:
        probe = (
            "const mod = await import(process.argv[1]);"
            "const events = [];"
            "mod.default({ on(name) { events.push(name); } });"
            "process.stdout.write(JSON.stringify(events));"
        )
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", probe, deployed.as_uri()],
            check=True,
            capture_output=True,
            text=True,
        )
        events = json.loads(proc.stdout)
        assert "context" in events
        assert "session_before_compact" not in events


def test_sync_writable_json_activation_and_script(tmp_path: Path) -> None:
    """Verify agents.nix and legacy-static.nix sync Pi, Claude, Gemini, and
    Karabiner JSON configs as writable files and exercise sync-writable-json.py."""
    agents_src = (REPO_ROOT / "nix/home/profiles/agents.nix").read_text()
    legacy_src = (REPO_ROOT / "nix/home/profiles/legacy-static.nix").read_text()
    assert "settings = piAgentSettings;" not in agents_src
    assert 'syncAgentSettings = lib.hm.dag.entryAfter [ "restoreLinkCommand" ]' in agents_src
    assert "initializeKarabinerConfig = lib.mkIf capabilities.isMacbook" in legacy_src
    assert '"karabiner/karabiner.json"' in legacy_src
    assert "[[ -v DRY_RUN ]]" in agents_src

    # Verify piAgentSettings, claudeSettings, and geminiSettings evaluate cleanly.
    for profile in ("macbook", "cloudtop"):
        is_cloudtop = profile == "cloudtop"
        nix_env = {
            "isCloudtop": is_cloudtop,
            "isMacbook": profile == "macbook",
            "homeDir": "/Users/ervin" if profile == "macbook" else "/home/ervinadrian",
            "capabilities": {"isLinux": profile != "macbook", "isServer": False},
        }
        pi_settings = _eval_nix_binding(agents_src, r"piAgentSettings\s*=\s*", nix_env)
        claude_settings = _eval_nix_binding(agents_src, r"claudeSettings\s*=\s*", nix_env)
        gemini_settings = _eval_nix_binding(agents_src, r"geminiSettings\s*=\s*", nix_env)
        assert pi_settings["defaultProvider"] == ("google" if is_cloudtop else "claude-bridge")
        assert pi_settings["defaultModel"] == (
            "gemini-4-neon" if is_cloudtop else "claude-opus-5-6"
        )
        assert pi_settings["skills"] == ["!skills/ponytail", "!skills/ponytail-*"]
        assert claude_settings["model"] == ("sonnet[1m]" if is_cloudtop else "sonnet")
        assert claude_settings["cleanupPeriodDays"] == 365
        assert ("UserPromptSubmit" in claude_settings["hooks"]) == (not is_cloudtop)
        has_quota_start = any(
            "quota-watch" in hook.get("command", "")
            for entry in claude_settings["hooks"]["SessionStart"]
            for hook in entry.get("hooks", [])
        )
        assert has_quota_start == (not is_cloudtop)
        assert gemini_settings["skills"] == ["~/.agents/skills"]
        assert gemini_settings["general"]["sessionRetention"]["maxAge"] == "365d"

    # Keep chezmoi templates aligned and ensure activation enforces retention.
    assert (
        '"cleanupPeriodDays": 365'
        in (REPO_ROOT / "dot_claude/private_settings.json.tmpl").read_text()
    )
    assert '"maxAge": "365d"' in (REPO_ROOT / "dot_gemini/settings.json.tmpl").read_text()
    assert "--preserve cleanupPeriodDays" not in agents_src
    assert "--preserve general" not in agents_src
    assert "sync-t3-antigravity-hooks.py" in agents_src
    assert (
        '".gemini/config/hooks.json".source = ../../../dot_gemini/config/hooks.json;'
        in agents_src
    )
    assert '".gemini/config/skills.json".text = builtins.toJSON {' in agents_src
    cloudtop_agents_md = render_template(
        (REPO_ROOT / "dot_agents/AGENTS.md.tmpl").read_text(),
        conditions={".is_cloudtop": True},
        values={'include "dot_agents/cloudtop.md.age" | decrypt | trim': "PRIVATE_RULES"},
    )
    for forbidden in ("T3 Code", "quota-watch", "claude-bridge", "antigravity/", "openai-codex"):
        assert forbidden not in cloudtop_agents_md
    assert "google/gemini-4-neon:high" in cloudtop_agents_md
    assert "google/gemini-helium:high" in cloudtop_agents_md
    personal_agents_md = render_template(
        (REPO_ROOT / "dot_agents/AGENTS.md.tmpl").read_text(),
        conditions={".is_cloudtop": False},
    )
    for expected in (
        "T3 Code",
        "quota-watch",
        "claude-bridge/claude-opus-5-6",
        "antigravity/gemini-helium",
        "Gemini 20%",
    ):
        assert expected in personal_agents_md
    for common_rule in (
        "uname -n",
        "rev-parse --show-toplevel",
        "active MCP tool catalog",
    ):
        assert common_rule in cloudtop_agents_md
        assert common_rule in personal_agents_md
    personal_pi_agents_md = render_template(
        (REPO_ROOT / "dot_pi/private_agent/AGENTS.md.tmpl").read_text(),
        conditions={".is_cloudtop": False, "not .is_cloudtop": True},
        values={'includeTemplate "dot_agents/AGENTS.md.tmpl" .': personal_agents_md},
    )
    fallback_section = personal_pi_agents_md.split("## Fallback Policy", 1)[1].split(
        "## Git Worktree Policy", 1
    )[0]
    assert "at or below Claude 30%" in personal_agents_md
    assert "15%" not in personal_pi_agents_md
    assert "20%" not in fallback_section
    assert "Runtime & Quota" in fallback_section
    for forbidden_id in ("openai-codex", "google/", "gpt-", "gemini-"):
        assert forbidden_id not in fallback_section
    assert "unavailable host async runtime" in personal_pi_agents_md
    assert "direct single-child async launch is unavailable or fails" in personal_pi_agents_md
    assert (
        "only after both direct async launch and the single-worker async workflow are unavailable or fail"
        in personal_pi_agents_md
    )

    script = REPO_ROOT / "nix/scripts/sync-writable-json.py"
    assert os.access(script, os.X_OK)

    defaults_v1 = {
        "defaultModel": "claude-opus-5-6",
        "defaultProvider": "claude-bridge",
        "defaultThinkingLevel": "medium",
        "packages": ["npm:pi-effort"],
        "theme": "dark",
    }
    defaults_file = tmp_path / "defaults.json"
    defaults_file.write_text(json.dumps(defaults_v1))

    target = tmp_path / ".pi/agent/settings.json"
    preserve_args = [
        "--preserve",
        "defaultThinkingLevel",
        "--preserve",
        "defaultModel",
        "--preserve",
        "defaultProvider",
        "--preserve",
        "lastChangelogVersion",
        "--preserve",
        "extensionChangelogVersions",
    ]

    # 1. Dry-run on missing file creates nothing.
    dry = subprocess.run(
        [str(script), "--dry-run", *preserve_args, str(target), str(defaults_file)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "Would sync writable JSON settings" in dry.stdout
    assert not target.exists()

    # 2. Initial activation writes a regular mode 0600 file.
    subprocess.run([str(script), *preserve_args, str(target), str(defaults_file)], check=True)
    assert target.is_file() and not target.is_symlink()
    assert (target.stat().st_mode & 0o777) == 0o600
    assert json.loads(target.read_text()) == defaults_v1

    # 3. Runtime edits to preserved keys survive a Nix defaults update.
    runtime_data = json.loads(target.read_text())
    runtime_data["defaultThinkingLevel"] = "xhigh"
    runtime_data["defaultModel"] = "gemini-4-neon"
    runtime_data["defaultProvider"] = "antigravity"
    runtime_data["lastChangelogVersion"] = "1.7.0"
    runtime_data["extensionChangelogVersions"] = {"pi-effort": "1.0.0"}
    runtime_data["theme"] = "light"
    target.write_text(json.dumps(runtime_data))

    defaults_v2 = {
        **defaults_v1,
        "packages": ["npm:pi-effort", "npm:pi-loop"],
        "theme": "dark",
    }
    defaults_file.write_text(json.dumps(defaults_v2))
    subprocess.run([str(script), *preserve_args, str(target), str(defaults_file)], check=True)
    merged = json.loads(target.read_text())
    assert merged["packages"] == ["npm:pi-effort", "npm:pi-loop"]
    assert merged["theme"] == "dark"
    assert merged["defaultThinkingLevel"] == "xhigh"
    assert merged["defaultModel"] == "gemini-4-neon"
    assert merged["defaultProvider"] == "antigravity"
    assert merged["lastChangelogVersion"] == "1.7.0"
    assert merged["extensionChangelogVersions"] == {"pi-effort": "1.0.0"}

    # 4. Existing symlink (e.g. old Nix store symlink) is replaced with a regular file.
    store_copy = tmp_path / "store-settings.json"
    store_copy.write_text(json.dumps(merged))
    target.unlink()
    target.symlink_to(store_copy)
    assert target.is_symlink()
    subprocess.run([str(script), *preserve_args, str(target), str(defaults_file)], check=True)
    assert target.is_file() and not target.is_symlink()
    assert json.loads(target.read_text()) == merged

    # 5. Seed-only mode replaces a symlink once, then never overwrites local edits.
    karabiner = tmp_path / ".config/karabiner/karabiner.json"
    karabiner.parent.mkdir(parents=True)
    karabiner.symlink_to(defaults_file)
    subprocess.run([str(script), "--seed-only", str(karabiner), str(defaults_file)], check=True)
    assert karabiner.is_file() and not karabiner.is_symlink()
    karabiner.write_text('{"custom": true}\n')
    subprocess.run([str(script), "--seed-only", str(karabiner), str(defaults_file)], check=True)
    assert json.loads(karabiner.read_text()) == {"custom": True}

    # 6. Malformed existing JSON falls back cleanly to Nix defaults.
    target.write_text("{not json")
    subprocess.run([str(script), *preserve_args, str(target), str(defaults_file)], check=True)
    assert json.loads(target.read_text()) == defaults_v2

    # 7. Non-regular directory target is refused without destructive removal.
    dir_target = tmp_path / "dir-target"
    dir_target.mkdir()
    refused = subprocess.run(
        [str(script), str(dir_target), str(defaults_file)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "refusing" in refused.stderr
    assert dir_target.is_dir()


def test_sync_writable_json_merge_for_pi_auth(tmp_path: Path) -> None:
    agents_src = (REPO_ROOT / "nix/home/profiles/agents.nix").read_text()
    auth_activation = agents_src.rsplit("lib.optionalString (!isCloudtop)", 1)[1].split("''}", 1)[
        0
    ]
    assert "--merge" in auth_activation
    assert '"${config.home.homeDirectory}/.pi/agent/auth.json"' in auth_activation

    script = REPO_ROOT / "nix/scripts/sync-writable-json.py"
    defaults = tmp_path / "defaults.json"
    defaults.write_text(
        json.dumps(
            {
                "claude-bridge": {
                    "type": "api_key",
                    "key": "not-used",
                    "env": {"CLAUDE_CODE_ENTRYPOINT": "pi-claude-bridge"},
                }
            }
        )
    )
    target = tmp_path / ".pi/agent/auth.json"
    existing = {
        "google": {"key": "google-secret-placeholder", "nested": [1, "two"]},
        "openai-codex": {"refresh": "codex-secret-placeholder"},
        "claude-bridge": {"type": "api_key", "key": "stale"},
    }
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(existing))
    subprocess.run([str(script), "--merge", str(target), str(defaults)], check=True)
    merged = json.loads(target.read_text())
    assert merged["google"] == existing["google"]
    assert merged["openai-codex"] == existing["openai-codex"]
    assert merged["claude-bridge"] == json.loads(defaults.read_text())["claude-bridge"]

    target.write_text(json.dumps(merged))
    target.chmod(0o644)
    subprocess.run([str(script), "--merge", "--dry-run", str(target), str(defaults)], check=True)
    assert (target.stat().st_mode & 0o777) == 0o644
    subprocess.run([str(script), "--merge", str(target), str(defaults)], check=True)
    assert (target.stat().st_mode & 0o777) == 0o600

    target.unlink()
    subprocess.run([str(script), "--merge", str(target), str(defaults)], check=True)
    assert json.loads(target.read_text()) == json.loads(defaults.read_text())
    assert (target.stat().st_mode & 0o777) == 0o600

    target.write_text('["do not replace"]\n')
    invalid_before = target.read_bytes()
    refused = subprocess.run(
        [str(script), "--merge", str(target), str(defaults)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "non-object JSON" in refused.stderr
    assert "do not replace" not in refused.stderr
    assert target.read_bytes() == invalid_before

    target.write_text('["do not log"]\n{}\n')
    invalid_before = target.read_bytes()
    refused = subprocess.run(
        [str(script), "--merge", str(target), str(defaults)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "do not log" not in refused.stderr
    assert target.read_bytes() == invalid_before

    target.unlink()
    dry = subprocess.run(
        [str(script), "--merge", "--dry-run", str(target), str(defaults)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "Would sync writable JSON settings" in dry.stdout
    assert not target.exists()

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(json.loads(defaults.read_text())))
    target.chmod(0o644)
    subprocess.run([str(script), "--merge", "--dry-run", str(target), str(defaults)], check=True)
    assert (target.stat().st_mode & 0o777) == 0o644

    target.unlink()
    linked_dir = tmp_path / "linked-dir"
    linked_dir.mkdir()
    target.symlink_to(linked_dir, target_is_directory=True)
    refused = subprocess.run(
        [str(script), "--merge", str(target), str(defaults)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "non-regular path" in refused.stderr
    assert list(linked_dir.iterdir()) == []

    # Locked target leaves file untouched and reports lock contention.
    target.unlink()
    target.write_text('{"x": 1}\n')
    lock_dir = Path(f"{target.resolve()}.lock")
    lock_dir.mkdir()
    try:
        runner = (
            "import runpy, sys, time\n"
            "time.sleep = lambda _s: None\n"
            "sys.argv = [sys.argv[1], *sys.argv[2:]]\n"
            "runpy.run_path(sys.argv[0], run_name='__main__')\n"
        )
        locked = subprocess.run(
            [sys.executable, "-c", runner, str(script), "--merge", str(target), str(defaults)],
            check=True,
            capture_output=True,
            text=True,
        )
        assert "auth file is locked" in locked.stderr
        assert target.read_text() == '{"x": 1}\n'
    finally:
        lock_dir.rmdir()

    # Read-only parent fails fast with non-zero exit instead of waiting for lock timeout.
    ro_dir = tmp_path / "ro-merge"
    ro_dir.mkdir()
    ro_dir.chmod(0o555)
    try:
        ro_res = subprocess.run(
            [str(script), "--merge", str(ro_dir / "auth.json"), str(defaults)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert ro_res.returncode == 1
        assert "Permission denied" in ro_res.stderr
    finally:
        ro_dir.chmod(0o755)


def test_ghostty_and_config_backed_packages_declared() -> None:
    desktop = (REPO_ROOT / "nix/home/profiles/desktop.nix").read_text()
    common = (REPO_ROOT / "nix/home/profiles/common.nix").read_text()
    agents = (REPO_ROOT / "nix/home/profiles/agents.nix").read_text()
    zsh = (REPO_ROOT / "nix/home/profiles/zsh.nix").read_text()
    darwin = (REPO_ROOT / "nix/darwin/macbook.nix").read_text()

    assert '"ghostty/config".text = ghosttyConfig;' in desktop
    assert "macos-option-as-alt = true" in desktop
    assert "CaskaydiaMono Nerd Font Mono" in desktop
    assert "CaskaydiaCove Nerd Font Mono" in desktop
    for pkg in (
        "alacritty",
        "ghostty-bin",
        "ghostty",
        "wezterm",
        "dunst",
        "picom",
        "packages/qtile.nix",
        "rofi",
        "spicetify-cli",
        "vscodium",
        "zathura",
        "pkgs.conky",
    ):
        assert pkg in desktop

    for pkg in ("glow", "herdr", "htop", "lf", "ueberzugpp", "vim"):
        assert pkg in common

    agent_packages_rhs = _extract_nix_binding(agents, r"(?m)^  agentPackages\s*=\s*")
    agent_list_match = re.fullmatch(
        r"\s*builtins\.filter\s*\(\s*package:\s*package\s*!=\s*null\s*\)\s*"
        r"\(\s*map\s*\(\s*name:\s*lib\.attrByPath\s*\[\s*name\s*\]\s*null\s*pkgs\s*\)\s*"
        r"(\[.*\])\s*\)\s*",
        agent_packages_rhs,
        re.DOTALL,
    )
    assert agent_list_match, f"Unexpected agentPackages expression: {agent_packages_rhs!r}"
    agent_packages = _eval_nix_binding(
        f"agentPackages = {agent_list_match.group(1)};",
        r"agentPackages\s*=\s*",
        {"homeDir": ""},
    )
    home_block = _extract_nix_binding(agents, r"(?m)^  home\s*=\s*")
    home_packages = _eval_nix_binding(
        home_block,
        r"(?m)^    packages\s*=\s*",
        {"homeDir": "", "agentPackages": agent_packages},
    )
    assert isinstance(home_packages, list)
    assert "codex" in home_packages
    assert "gemini-cli" not in home_packages

    assert "pkgs.zplug" in zsh

    # Home Manager owns these on macOS now; Homebrew should not duplicate them.
    for dup in ('"herdr"', '"htop"', '"lf"', '"zplug"', '"codex"', '"wezterm"'):
        assert dup not in darwin


def test_dot_zshenv_sets_xdg_and_zdotdir_defaults_under_env_i(tmp_path: Path) -> None:
    """dot_zshenv must default XDG_* and ZDOTDIR before sourcing env/*.zsh."""
    zshenv_path = REPO_ROOT / "dot_config/zsh/dot_zshenv"
    text = zshenv_path.read_text()
    source_idx = text.index('source "$ZDOTDIR"/env/vars.zsh')
    for var in (
        'export XDG_CACHE_HOME="${XDG_CACHE_HOME:-$HOME/.cache}"',
        'export XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"',
        'export XDG_DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"',
        'export XDG_STATE_HOME="${XDG_STATE_HOME:-$HOME/.local/state}"',
        'export ZDOTDIR="${ZDOTDIR:-$XDG_CONFIG_HOME/zsh}"',
    ):
        assert var in text[:source_idx]

    zsh = shutil.which("zsh")
    if not zsh:
        return

    env_dir = tmp_path / ".config/zsh/env"
    env_dir.mkdir(parents=True)
    for name in ("vars.zsh", "functions.zsh", "aliases.zsh", "bookmarks.zsh", "path.zsh"):
        (env_dir / name).write_text("")
    (env_dir / "vars.zsh").write_text(
        'RECORDED="$XDG_CACHE_HOME|$XDG_CONFIG_HOME|$XDG_DATA_HOME|$XDG_STATE_HOME|$ZDOTDIR"\n'
    )
    (tmp_path / ".config/zsh/.zshenv").write_text(text)

    out = subprocess.run(
        [
            "env",
            "-i",
            f"HOME={tmp_path}",
            zsh,
            "-f",
            "-c",
            'source "$HOME/.config/zsh/.zshenv"; printf "%s" "$RECORDED"',
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert out == (
        f"{tmp_path}/.cache|{tmp_path}/.config|{tmp_path}/.local/share|"
        f"{tmp_path}/.local/state|{tmp_path}/.config/zsh"
    )

    def locale_after(*env: str) -> str:
        return subprocess.run(
            [
                "env",
                "-i",
                f"HOME={tmp_path}",
                *env,
                zsh,
                "-f",
                "-c",
                'source "$HOME/.config/zsh/.zshenv"; printf "%s|%s" "$LANG" "${LC_ALL-unset}"',
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    # A forwarded C locale over ssh would make herdr panes render TUIs in ASCII.
    assert locale_after() == "C.UTF-8|unset"
    assert locale_after("SSH_CONNECTION=1 2 3 4", "LC_ALL=C") == "C.UTF-8|unset"
    assert locale_after("LANG=en_US.UTF-8", "LC_ALL=C") == "en_US.UTF-8|C"

    custom_cfg = tmp_path / "custom-cfg"
    custom_env_dir = custom_cfg / "custom-zsh/env"
    custom_env_dir.mkdir(parents=True)
    for name in ("functions.zsh", "aliases.zsh", "bookmarks.zsh", "path.zsh"):
        (custom_env_dir / name).write_text("")
    (custom_env_dir / "vars.zsh").write_text('RECORDED="$XDG_CONFIG_HOME|$ZDOTDIR"\n')
    preserved = subprocess.run(
        [
            "env",
            "-i",
            f"HOME={tmp_path}",
            f"XDG_CONFIG_HOME={custom_cfg}",
            f"ZDOTDIR={custom_cfg}/custom-zsh",
            zsh,
            "-f",
            "-c",
            f'source {shlex_quote(str(zshenv_path))}; printf "%s" "$RECORDED"',
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert preserved == f"{custom_cfg}|{custom_cfg}/custom-zsh"


def test_nix_uses_host_linux_zsh_and_exports_xdg_zdotdir_session_vars() -> None:
    common = (REPO_ROOT / "nix/home/profiles/common.nix").read_text()
    zsh = (REPO_ROOT / "nix/home/profiles/zsh.nix").read_text()

    assert "xdg.enable = true;" in common
    common_packages = _extract_nix_binding(common, r"(?m)^    packages\s*=\s*")
    assert not re.search(r"(?m)^\s*zsh\s*$", common_packages)

    assert "packages = [ pkgs.zplug ] ++ lib.optional capabilities.isMacbook pkgs.zsh;" in zsh
    assert "zshWrapped" not in zsh
    assert "symlinkJoin" not in zsh
    assert "execv(" not in zsh
    assert "overrideAttrs" not in zsh
    assert "/home/ervin" not in zsh
    assert 'sessionVariables.ZDOTDIR = "${config.xdg.configHome}/zsh";' in zsh
    assert (
        "systemd.user.sessionVariables = lib.mkIf capabilities.isLinux {\n"
        '    ZDOTDIR = "${config.xdg.configHome}/zsh";\n'
        "  };"
    ) in zsh


def test_cloudtop_only_terminal_zsh_launch_config() -> None:
    alacritty_tmpl = (REPO_ROOT / "dot_config/alacritty/alacritty.toml.tmpl").read_text()
    for profile, expected_cloudtop in (
        ("cloudtop", True),
        ("lenovo", False),
        ("hp", False),
        ("macbook", False),
    ):
        is_macbook = profile == "macbook"
        rendered = render_template(
            alacritty_tmpl,
            conditions={
                'eq .chezmoi.os "darwin"': is_macbook,
                ".is_macbook": is_macbook,
                ".is_cloudtop": expected_cloudtop,
            },
        )
        parsed = tomllib.loads(rendered)
        if expected_cloudtop:
            assert parsed["terminal"]["shell"]["program"] == "zsh"
        else:
            assert "terminal" not in parsed

    desktop = (REPO_ROOT / "nix/home/profiles/desktop.nix").read_text()
    assert '${lib.optionalString isCloudtop "command = zsh\\n"}' in desktop

    wezterm = (REPO_ROOT / "dot_config/wezterm/wezterm.lua").read_text()
    assert re.search(
        r'if is_cloudtop then\s+config\.default_prog = \{ "zsh" \}\s+end',
        wezterm,
    )


def test_ssh_permissions_and_tunnel_with_nix() -> None:
    if shutil.which("nix") is None:
        pytest.skip("nix CLI not installed")
    expr = """
let
  f = builtins.getFlake ("git+file://" + toString ./.);
  cfg = f.homeConfigurations."ervin@macbook-apple-silicon".config.home;
in {
  home = cfg.homeDirectory;
  activation = cfg.activation.initializeSshControlDirectory.data;
  tunnel = cfg.file."Library/LaunchAgents/local.t3-aslan-tunnel.plist".text;
  lenovoTunnel = cfg.file."Library/LaunchAgents/local.t3-lenovo-tunnel.plist".text;
}
"""
    proc = subprocess.run(
        ["nix", "eval", "--json", "--impure", "--expr", expr],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    config = json.loads(proc.stdout)
    ssh_dir = Path(config["home"]) / ".ssh"
    command = shlex_split(config["activation"].replace("\\\n", ""))
    assert command[2:] == ["-d", "-m", "0700", "--", str(ssh_dir), str(ssh_dir / "cm")]
    tunnel_plist = plistlib.loads(config["tunnel"].encode())
    tunnel = tunnel_plist["ProgramArguments"]
    assert tunnel_plist["ThrottleInterval"] == 30
    assert tunnel[tunnel.index("-S") + 1] == "none"
    forwards = [tunnel[i + 1] for i, arg in enumerate(tunnel) if arg == "-L"]
    assert forwards == [
        "127.0.0.1:13773:127.0.0.1:3773",
        "127.0.0.1:17375:127.0.0.1:17375",
        "127.0.0.1:17376:127.0.0.1:17374",
    ]
    lenovo_plist = plistlib.loads(config["lenovoTunnel"].encode())
    lenovo_args = lenovo_plist["ProgramArguments"]
    assert lenovo_plist["Label"] == "local.t3-lenovo-tunnel"
    assert lenovo_plist["ThrottleInterval"] == 120
    assert lenovo_args[lenovo_args.index("-S") + 1] == "none"
    assert lenovo_args[-1] == "lenovo"
    lenovo_forwards = [lenovo_args[i + 1] for i, arg in enumerate(lenovo_args) if arg == "-L"]
    assert lenovo_forwards == [
        "127.0.0.1:13774:127.0.0.1:3773",
        "127.0.0.1:17377:127.0.0.1:17374",
    ]


def test_launch_agent_reload_with_nix() -> None:
    if shutil.which("nix") is None:
        pytest.skip("nix CLI not installed")
    expr = """
let
  f = builtins.getFlake ("git+file://" + toString ./.);
  cfg = f.homeConfigurations."ervin@macbook-apple-silicon".config.home;
in {
  reload = cfg.activation.reloadLaunchAgents.data;
  quota = cfg.file."Library/LaunchAgents/local.quota-watch-http.plist".text;
  aslanExec = f.homeConfigurations."ervin@aslan".config.systemd.user.services.quota-watch-http.Service.ExecStart;
  lenovoExec = f.homeConfigurations."ervin@lenovo".config.systemd.user.services.quota-watch-http.Service.ExecStart;
  t3Hosts = builtins.filter (
    name: f.homeConfigurations.${name}.config.systemd.user.services ? t3-serve
  ) [ "ervin@aslan" "ervin@hp" "ervin@lenovo" ];
}
"""
    proc = subprocess.run(
        ["nix", "eval", "--json", "--impure", "--expr", expr],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    config = json.loads(proc.stdout)
    tokens = shlex_split(config["reload"].replace("\\\n", ""))
    script_idx = next(
        i for i, tok in enumerate(tokens) if tok.endswith("reload-launch-agents.sh")
    )
    assert tokens[script_idx + 1 :] == [
        "local.calibre-books-sync",
        "local.llama-server.router",
        "local.quota-watch-http",
        "local.splash.qwen36",
        "local.splash.qwen4",
        "local.t3-aslan-tunnel",
        "local.t3-lenovo-tunnel",
    ]
    quota_args = plistlib.loads(config["quota"].encode())["ProgramArguments"]
    assert quota_args[1].startswith("/nix/store/")
    assert quota_args[1].endswith("-executable_quota-watch")
    assert quota_args[2:] == [
        "--serve",
        "--peer",
        "aslan=http://127.0.0.1:17376/usage.json",
        "--peer-host",
        "127.0.0.1:17374",
        "--peer",
        "lenovo=http://127.0.0.1:17377/usage.json",
        "--peer-host",
        "127.0.0.1:17374",
    ]
    for key in ("aslanExec", "lenovoExec"):
        assert len(config[key]) == 1
        assert config[key][0].endswith("quota-watch --serve")
    assert config["t3Hosts"] == ["ervin@aslan"]


def test_antigravity_skills_json_with_nix() -> None:
    if shutil.which("nix") is None:
        pytest.skip("nix CLI not installed")
    expr = r"""
let
  f = builtins.getFlake ("git+file://" + toString ./.);
  entry = cfg:
    let
      file = cfg.home.file;
      has = builtins.hasAttr ".gemini/config/skills.json" file;
      skills = builtins.filter (k: builtins.match "\\.agents/skills/.+" k != null) (builtins.attrNames file);
    in {
      inherit has skills;
      homeDir = cfg.home.homeDirectory;
      text = if has then file.".gemini/config/skills.json".text else "";
    };
in {
  cloudtop = entry f.homeConfigurations."ervinadrian@cloudtop".config;
  aslan = entry f.homeConfigurations."ervin@aslan".config;
  hp = entry f.homeConfigurations."ervin@hp".config;
  lenovo = entry f.homeConfigurations."ervin@lenovo".config;
  homeMac = entry f.homeConfigurations."ervin@macbook-apple-silicon".config;
  darwinMac = entry f.darwinConfigurations."macbook-apple-silicon".config.home-manager.users.ervin;
}
"""
    proc = subprocess.run(
        ["nix", "eval", "--json", "--impure", "--expr", expr],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    hosts = json.loads(proc.stdout)
    assert not hosts["cloudtop"]["has"]
    for name in ("aslan", "hp", "lenovo", "homeMac", "darwinMac"):
        h = hosts[name]
        assert h["has"], name
        data = json.loads(h["text"])
        assert len(data["entries"]) == 1, name
        skills_dir = data["entries"][0]["path"]
        assert skills_dir.startswith("/"), (name, skills_dir)
        assert skills_dir == f"{h['homeDir']}/.agents/skills", (name, skills_dir)
        assert h["skills"], name
        assert all(f"{h['homeDir']}/{k}".startswith(skills_dir + "/") for k in h["skills"]), name


def test_macbook_cli_brews_moved_to_nix() -> None:
    darwin = (REPO_ROOT / "nix/darwin/macbook.nix").read_text()
    completions = (REPO_ROOT / "dot_config/zsh/rc/completions.zsh.tmpl").read_text()
    zsh = (REPO_ROOT / "nix/home/profiles/zsh.nix").read_text()
    aliases = (REPO_ROOT / "dot_config/zsh/env/aliases.zsh.tmpl").read_text()
    ops_doc = (REPO_ROOT / "markdown/nix-operations.md").read_text()

    for removed in (
        '"coreutils"',
        '"diffutils"',
        '"parallel"',
        '"tree"',
        '"watch"',
        '"prettier"',
        '"markdownlint-cli2"',
        '"olets/tap/zsh-abbr"',
        '"olets/tap"',
    ):
        assert removed not in darwin

    assert "share/zsh-abbr" not in completions
    assert "${pkgs.zsh-abbr}/share/zsh/zsh-abbr/zsh-abbr.plugin.zsh" in zsh
    assert "${pkgs.zsh-abbr}/share/zsh/zsh-abbr/completions" in zsh
    assert (
        '(( $+commands[parallel-moreutils] )) && alias parallel="parallel-moreutils"' in aliases
    )
    rendered_mac_aliases = render_template(
        aliases,
        conditions={
            ".is_macbook": True,
            ".is_cloudtop": False,
            "not .is_cloudtop": True,
            ".is_linux": False,
            ".is_arch": False,
        },
    )
    assert "alias parallel=" not in rendered_mac_aliases

    assert "### Handing off migrated Homebrew CLI formulae" in ops_doc
    assert 'brew uses --installed "$formula"' in ops_doc
    assert 'brew uses --installed "${migrated[@]}"' not in ops_doc
    assert 'test "$missing" -eq 0' in ops_doc
    for formula in (
        "coreutils",
        "diffutils",
        "parallel",
        "tree",
        "watch",
        "prettier",
        "markdownlint-cli2",
        "olets/tap/zsh-abbr",
    ):
        assert formula in ops_doc


def test_macbook_cli_packages_with_nix(tmp_path: Path) -> None:
    if shutil.which("nix") is None:
        pytest.skip("nix CLI not installed")
    expr = r"""
let
  f = builtins.getFlake ("git+file://" + toString ./.);
  pkgsDarwin = import f.inputs.nixpkgs {
    system = "aarch64-darwin";
    config.allowUnfree = true;
  };
  inspect = pkgs: {
    names = map (p: p.name or p.pname or "") pkgs;
    paths = map (p: p.outPath) pkgs;
  };
  darwinCfg = f.darwinConfigurations."macbook-apple-silicon".config;
in {
  homeMac = inspect f.homeConfigurations."ervin@macbook-apple-silicon".config.home.packages;
  darwinMac = inspect darwinCfg.home-manager.users.ervin.home.packages;
  brews = map (b: b.name) darwinCfg.homebrew.brews;
  taps = map (t: t.name) darwinCfg.homebrew.taps;
  coreutilsUnprefixed = pkgsDarwin.coreutils.outPath;
  coreutilsPrefixed = pkgsDarwin.coreutils-prefixed.outPath;
}
"""
    proc = subprocess.run(
        ["nix", "eval", "--json", "--impure", "--expr", expr],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    data = json.loads(proc.stdout)

    for brew in (
        "coreutils",
        "diffutils",
        "parallel",
        "tree",
        "watch",
        "prettier",
        "markdownlint-cli2",
        "olets/tap/zsh-abbr",
    ):
        assert brew not in data["brews"]
    assert "olets/tap" not in data["taps"]

    for key in ("homeMac", "darwinMac"):
        names = data[key]["names"]
        paths = set(data[key]["paths"])
        assert data["coreutilsPrefixed"] in paths, key
        assert data["coreutilsUnprefixed"] not in paths, key
        for prefix in (
            "coreutils-darwin-unprefixed",
            "diffutils-",
            "parallel-",
            "tree-",
            "watch-procps-",
            "prettier-",
            "markdownlint-cli2-",
        ):
            assert any(n.startswith(prefix) for n in names), (key, prefix)

    no_conflict_coreutils = (
        "b2sum",
        "base32",
        "basenc",
        "factor",
        "hostid",
        "nproc",
        "numfmt",
        "pinky",
        "ptx",
        "shred",
        "shuf",
        "tac",
        "timeout",
    )
    cross_platform_cmds = ("parallel", "tree", "watch", "prettier", "markdownlint-cli2")

    def build_out(attr: str) -> Path:
        return Path(
            subprocess.run(
                ["nix", "build", "--impure", "--no-link", "--print-out-paths", attr],
                cwd=REPO_ROOT,
                check=True,
                capture_output=True,
                text=True,
                timeout=300,
            ).stdout.strip()
        )

    if sys.platform == "darwin":
        hm_act = build_out('.#homeConfigurations."ervin@macbook-apple-silicon".activationPackage')
        darwin_path = build_out(
            '.#darwinConfigurations."macbook-apple-silicon".config.home-manager.users.ervin.home.path'
        )
        profile_bins = [hm_act / "home-path/bin", darwin_path / "bin"]
        expected_cmds = (
            *no_conflict_coreutils,
            "gdate",
            "gstat",
            "gcp",
            "gchmod",
            "garch",
            "gnproc",
            "gshuf",
            "gsha256sum",
            "diff",
            "cmp",
            *cross_platform_cmds,
        )
        forbidden_bsd = (
            "date",
            "stat",
            "cp",
            "chmod",
            "arch",
            "mv",
            "rm",
            "ln",
            "ls",
            "cat",
            "head",
            "tail",
            "sort",
            "mktemp",
            "realpath",
            "stdbuf",
            "truncate",
            "dircolors",
            "ps",
            "kill",
            "top",
            "uptime",
        )
        for cmd in no_conflict_coreutils:
            for sys_dir in ("/bin", "/usr/bin", "/sbin", "/usr/sbin"):
                assert not (Path(sys_dir) / cmd).exists(), (sys_dir, cmd)
        for bin_dir in profile_bins:
            for cmd in expected_cmds:
                assert os.access(bin_dir / cmd, os.X_OK), (bin_dir, cmd)
            for cmd in forbidden_bsd:
                assert not (bin_dir / cmd).exists(), (bin_dir, cmd)
        check_bin = darwin_path / "bin"
        zsh_bin = str(check_bin / "zsh")
        zdotdir = hm_act / "home-files/.config/zsh"
        bsd_cmds = ("date", "stat", "cp", "chmod", "arch")
        lookup_cmds = (
            "b2sum",
            "nproc",
            "numfmt",
            "shuf",
            "tac",
            "gdate",
            "diff",
            *cross_platform_cmds,
        )
    else:
        hm_act = build_out('.#homeConfigurations."ervin@lenovo".activationPackage')
        check_bin = hm_act / "home-path/bin"
        for cmd in cross_platform_cmds:
            assert os.access(check_bin / cmd, os.X_OK), (check_bin, cmd)
        zsh_bin = shutil.which("zsh") or ""
        zdotdir = hm_act / "home-files/.config/zsh"
        bsd_cmds = ()
        lookup_cmds = cross_platform_cmds

    if zsh_bin:
        clean_home = tmp_path / "clean-home"
        clean_home.mkdir(mode=0o700)
        fake_moreutils = tmp_path / "fake-moreutils"
        fake_moreutils.mkdir()
        fake_parallel = fake_moreutils / "parallel-moreutils"
        fake_parallel.write_text("#!/bin/sh\nexit 0\n")
        fake_parallel.chmod(0o755)
        lines = [
            f"export ZDOTDIR={shlex_quote(str(zdotdir))}",
            f"export XDG_CACHE_HOME={shlex_quote(str(clean_home / '.cache'))}",
            'source "$ZDOTDIR/env/aliases.zsh"',
            'print -r -- "PARALLEL_TYPE=$(whence -w parallel)"',
            'source "$ZDOTDIR/nix/plugins.zsh"',
            "_load_zsh_abbr",
            'print -r -- "ABBR_TMPDIR=$ABBR_TMPDIR"',
            'print -r -- "HAS_ABBR=${+functions[abbr]}"',
            'print -r -- "FPATH_ABBR=${(j: :)${(M)fpath:#*zsh-abbr*}}"',
        ]
        for cmd in lookup_cmds:
            lines.append(f'print -r -- "CMD:{cmd}=$(whence -p {cmd})"')
        for cmd in bsd_cmds:
            lines.append(f'print -r -- "BSD:{cmd}=$(whence -p {cmd})"')
        zsh_path = (
            f"{check_bin}:{fake_moreutils}:/usr/bin:/bin"
            if sys.platform == "darwin"
            else f"{check_bin}:/usr/bin:/bin"
        )
        zsh_out = subprocess.run(
            [
                "env",
                "-i",
                f"HOME={clean_home}",
                f"PATH={zsh_path}",
                zsh_bin,
                "-f",
                "-c",
                "\n".join(lines),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        ).stdout
        kv = dict(line.split("=", 1) for line in zsh_out.splitlines() if "=" in line)
        if sys.platform == "darwin":
            assert kv["PARALLEL_TYPE"] == "parallel: command"
        else:
            has_host_moreutils = (
                shutil.which("parallel-moreutils", path="/usr/bin:/bin") is not None
            )
            assert kv["PARALLEL_TYPE"] == (
                "parallel: alias" if has_host_moreutils else "parallel: command"
            )
            for test_path, expected_type in (
                (f"{check_bin}:{fake_moreutils}", "parallel: alias"),
                (str(check_bin), "parallel: command"),
            ):
                alias_out = subprocess.run(
                    [
                        "env",
                        "-i",
                        f"HOME={clean_home}",
                        f"PATH={test_path}",
                        zsh_bin,
                        "-f",
                        "-c",
                        f"export ZDOTDIR={shlex_quote(str(zdotdir))}\n"
                        'source "$ZDOTDIR/env/aliases.zsh"\n'
                        'print -r -- "$(whence -w parallel)"',
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=30,
                ).stdout.strip()
                assert alias_out == expected_type, (test_path, alias_out)
        assert kv["ABBR_TMPDIR"] == f"{clean_home}/.cache/zsh-abbr-tmp/"
        assert kv["HAS_ABBR"] == "1"
        assert "/nix/store/" in kv["FPATH_ABBR"]
        assert "/opt/homebrew" not in kv["FPATH_ABBR"]
        for cmd in lookup_cmds:
            assert kv[f"CMD:{cmd}"] == str(check_bin / cmd), (cmd, kv[f"CMD:{cmd}"])
        for cmd in bsd_cmds:
            assert kv[f"BSD:{cmd}"] in (f"/bin/{cmd}", f"/usr/bin/{cmd}"), (
                cmd,
                kv[f"BSD:{cmd}"],
            )


def _load_hm_secrets_module():
    path = REPO_ROOT / "nix/scripts/check-hm-secrets.py"
    spec = importlib.util.spec_from_file_location("check_hm_secrets", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("profile", sorted(parity.PROFILES))
def test_hm_secrets_check_passes_for_all_profiles(profile: str, tmp_path: Path) -> None:
    """Standalone check-hm-secrets.py validates all profiles without chezmoi."""
    hm_secrets = _load_hm_secrets_module()
    meta = parity.PROFILES[profile]
    require_qtile = bool(meta["is_linux"]) and not bool(meta["is_server"])
    hm_dir = tmp_path / profile
    hm_dir.mkdir()
    _materialize_nix_profile(profile, hm_dir)

    assert (
        hm_secrets.check_profile_secrets(
            profile=profile,
            hm_dir=hm_dir,
            require_qtile_settings=require_qtile,
        )
        == []
    )

    cli = REPO_ROOT / "nix/scripts/check-hm-secrets.py"
    cmd = [sys.executable, str(cli), "--profile", profile, "--hm-files", str(hm_dir)]
    if require_qtile:
        cmd.append("--require-qtile-settings")
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"CLI failed for {profile}:\n{proc.stdout}\n{proc.stderr}"
    assert f"PASS: [{profile}]" in proc.stdout


def test_hm_secrets_check_catches_leaks_and_missing_guards(tmp_path: Path) -> None:
    """Standalone secret check fails on leaked vars.zsh secrets, missing loader, or Qtile API key."""
    hm_secrets = _load_hm_secrets_module()
    cli = REPO_ROOT / "nix/scripts/check-hm-secrets.py"

    # 1. Leaked secret export in vars.zsh
    hm_leak = tmp_path / "leak"
    hm_leak.mkdir()
    _materialize_nix_profile("lenovo", hm_leak)
    vars_file = hm_leak / ".config/zsh/env/vars.zsh"
    vars_file.write_text(vars_file.read_text() + '\nexport OPENWEATHER_API_KEY="leaked"\n')
    leak_errors = hm_secrets.check_profile_secrets(
        profile="lenovo", hm_dir=hm_leak, require_qtile_settings=True
    )
    assert any("OPENWEATHER_API_KEY" in err for err in leak_errors)
    cli_args = [sys.executable, str(cli), "--profile", "lenovo", "--require-qtile-settings"]
    proc = subprocess.run(
        [*cli_args, "--hm-files", str(hm_leak)], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 1 and "OPENWEATHER_API_KEY" in proc.stderr

    # 2. Missing runtime/sops-nix secrets loader in vars.zsh
    hm_no_loader = tmp_path / "no-loader"
    hm_no_loader.mkdir()
    _materialize_nix_profile("aslan", hm_no_loader)
    (hm_no_loader / ".config/zsh/env/vars.zsh").write_text("export EDITOR=nvim\n")
    assert any(
        "secrets loader" in err
        for err in hm_secrets.check_profile_secrets(profile="aslan", hm_dir=hm_no_loader)
    )

    # 3. Non-empty openweather_api_key and missing Qtile settings.json
    hm_qtile = tmp_path / "qtile-key"
    hm_qtile.mkdir()
    _materialize_nix_profile("lenovo", hm_qtile)
    qtile_file = hm_qtile / ".config/qtile/json/settings.json"
    qtile_data = json.loads(qtile_file.read_text())
    qtile_data["openweather_api_key"] = "secret-api-key"
    qtile_file.write_text(json.dumps(qtile_data))
    assert any(
        "openweather_api_key" in err
        for err in hm_secrets.check_profile_secrets(
            profile="lenovo", hm_dir=hm_qtile, require_qtile_settings=True
        )
    )
    qtile_file.unlink()
    missing_proc = subprocess.run(
        [*cli_args, "--hm-files", str(hm_qtile)], capture_output=True, text=True, check=False
    )
    assert missing_proc.returncode == 1 and "missing from desktop Linux" in missing_proc.stderr


def test_parity_qtile_settings_mismatch_never_leaks_secret_value(tmp_path: Path) -> None:
    """Parity mismatch diagnostics for Qtile settings.json report field names without values."""
    chezmoi_dir, hm_dir = tmp_path / "chezmoi", tmp_path / "hm"
    rel = ".config/qtile/json/settings.json"
    secret_marker = "SYNTHETIC_OPENWEATHER_SECRET_MARKER_98765"
    _write_file(chezmoi_dir, rel, json.dumps({"openweather_api_key": "x", "theme": "mocha"}))
    _write_file(hm_dir, rel, json.dumps({"openweather_api_key": secret_marker, "theme": "latte"}))
    joined = "\n".join(
        parity.compare_profile_trees(
            repo=REPO_ROOT, profile="lenovo", chezmoi_dir=chezmoi_dir, hm_dir=hm_dir
        )
    )
    assert "openweather_api_key" in joined and "theme" in joined
    assert secret_marker not in joined


def test_flake_statusline_and_hm_secrets_checks_are_chezmoi_free() -> None:
    """flake.nix renders statusline via template.nix and wires standalone hm-secrets for all systems."""
    flake = (REPO_ROOT / "flake.nix").read_text()

    statusline_block = _extract_nix_binding(flake, r"renderedStatuslineSources\s*=\s*")
    assert "templateLib.renderTemplate" in statusline_block
    assert "./dot_claude/executable_statusline.sh.tmpl" in statusline_block
    assert "renderTemplate profile" not in statusline_block
    assert "chezmoi" not in statusline_block

    assert "./nix/scripts/check-hm-secrets.py" in flake
    assert "hm-secrets = hmSecretsCheckFor system (homeTargetsFor system);" in flake
    assert "--require-qtile-settings" in flake
