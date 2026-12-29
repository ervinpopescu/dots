"""Tracked T3 Code preferences: allowlist and activation behaviour."""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA = REPO_ROOT / "nix/data/t3"
SCRIPT = REPO_ROOT / "nix/scripts/sync-writable-json.py"
TRACKED = sorted(DATA.glob("*.json"))

# Adding a key here is a decision to publish it. Never add hosts, connections,
# accounts, provider instances, project ids or paths, per-project overrides,
# microphones, custom words, onboarding dates or tokens.
ALLOWED = set(
    """
agentFeedback appearanceContrast chatWidth composerRichTextEnabled confirmQuit
confirmTerminalClose confirmThreadArchive confirmThreadDelete confirmThreadUnpin
defaultAutoPull defaultModelSelection deleteOldToolCalls diffColorScheme
diffFilesCollapsed diffIgnoreWhitespace diffLayout effortDisplay
environmentIcon environmentIdentificationMode favorites fileLinkOpenTarget
followUpBehavior fontFamilyCode fontFamilyComposer fontFamilySans
fontFamilyTerminal fontSizeCode fontSizeInterface fontSizePrompt fontSizeTerminal
fontSmoothing glassOpacity hostRequestNotificationsEnabled htmlPreviewWidth
idleCompaction inAppNotificationsEnabled language notificationMode
notificationsOnlyWhenNeeded panelAnimationDurationMs pullRequestLinksOpenInApp
removeAgentCreditsOnMerge sendShortcut showSkillsInSlashMenu
sideThreadOpenTarget sidebarProjectGroupingMode sidebarProjectSortOrder
sidebarThreadGroupTint sidebarThreadSortOrder sidebarWorkingShelfEnabled
storageCleanup threadGroupsEnabled threadPopoutWindowsEnabled timestampFormat
toolCallVisibility usageHistoryRetentionDays usageLimitsShowUsed wordWrap
""".split()
)
# Objects may only hold these keys, at any depth.
ALLOWED_NESTED = {
    "mode",
    "instanceId",
    "model",
    "options",
    "id",
    "value",
    "provider",
    "worktreeOnMerge",
}
# Public built-in provider/instance IDs only (never custom instances or endpoints).
ALLOWED_INSTANCE_IDS = {"antigravity", "claudeAgent", "codex", "pi"}
# Approved public model IDs only (never private endpoints or internal codenames).
ALLOWED_MODELS = {
    "claude-opus-5-5",
    "claude-opus-5-6",
    "claude-sonnet-5-6",
    "gemini-4-neon",
    "gemini-helium",
    "gpt-6.3-astra",
}
ALLOWED_MODEL_OPTIONS = {
    "reasoningEffort": {"low", "medium", "high", "xhigh"},
    "serviceTier": {"default", "fast", "flex"},
}
ALLOWED_AGENT_FEEDBACK_MODES = {"auto", "manual", "off"}


def nested_keys(value):
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from nested_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from nested_keys(child)


def validation_errors(settings):
    errors = set(settings) - ALLOWED
    for value in settings.values():
        errors |= set(nested_keys(value)) - ALLOWED_NESTED

    if "agentFeedback" in settings:
        fb = settings["agentFeedback"]
        if not isinstance(fb, dict) or fb.get("mode") not in ALLOWED_AGENT_FEEDBACK_MODES:
            errors.add("agentFeedback.mode")

    if "defaultModelSelection" in settings:
        sel = settings["defaultModelSelection"]
        if not isinstance(sel, dict):
            errors.add("defaultModelSelection")
        else:
            if sel.get("instanceId") not in ALLOWED_INSTANCE_IDS:
                errors.add("defaultModelSelection.instanceId")
            if sel.get("model") not in ALLOWED_MODELS:
                errors.add("defaultModelSelection.model")
            options = sel.get("options", [])
            if not isinstance(options, list):
                errors.add("defaultModelSelection.options")
            else:
                for opt in options:
                    if not isinstance(opt, dict) or set(opt) != {"id", "value"}:
                        errors.add("defaultModelSelection.options")
                        continue
                    opt_id = opt["id"]
                    if opt_id not in ALLOWED_MODEL_OPTIONS:
                        errors.add(f"defaultModelSelection.options.{opt_id}")
                    elif opt["value"] not in ALLOWED_MODEL_OPTIONS[opt_id]:
                        errors.add(f"defaultModelSelection.options.{opt_id}.value")

    if "favorites" in settings:
        favs = settings["favorites"]
        if not isinstance(favs, list):
            errors.add("favorites")
        else:
            for fav in favs:
                if (
                    not isinstance(fav, dict)
                    or set(fav) != {"provider", "model"}
                    or fav["provider"] not in ALLOWED_INSTANCE_IDS
                    or fav["model"] not in ALLOWED_MODELS
                ):
                    errors.add("favorites")
                    break

    return errors


def _make_stub(bin_dir: Path, name: str, body: str) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / name
    stub.write_text(f"#!/usr/bin/env bash\n{body}\n")
    stub.chmod(0o755)
    return stub


def _missing_tool(reason: str):
    """Skip on a developer machine; in CI a missing tool is a failure."""
    if os.environ.get("CI"):
        pytest.fail(reason)
    pytest.skip(reason)


def _find_gnu_ln() -> str:
    # Ubuntu ships uutils as `ln` and GNU as `gnuln`; Homebrew uses `gln`.
    for name in ("ln", "gnuln", "gln"):
        path = shutil.which(name)
        if path:
            ver = subprocess.run([path, "--version"], capture_output=True, text=True)
            if ver.returncode == 0 and "GNU coreutils" in ver.stdout:
                return path
    if shutil.which("nix"):
        proc = subprocess.run(
            [
                "nix",
                "build",
                "--no-link",
                "--print-out-paths",
                "--impure",
                "--expr",
                '(builtins.getFlake ("git+file://" + toString ./.))'
                ".inputs.nixpkgs.legacyPackages.${builtins.currentSystem}.coreutils",
            ],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        return str(Path(proc.stdout.strip()) / "bin/ln")
    _missing_tool("GNU ln not available")


def _env_with_tools(tmp_path: Path, ps_body: str, gnu_ln: str | None = None) -> dict[str, str]:
    bin_dir = tmp_path / "stub-bin"
    _make_stub(bin_dir, "ps", ps_body)
    if gnu_ln is not None:
        link = bin_dir / "ln"
        if not link.exists() and not link.is_symlink():
            link.symlink_to(gnu_ln)
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    return env


def _env_with_ps(tmp_path: Path, ps_output: str, pid_map: dict[int, str] | None = None):
    cases = ""
    if pid_map:
        lines = []
        for pid, args in pid_map.items():
            lines.append(f'    {pid}) printf "%s\\n" {json.dumps(args)} ;;')
        cases = (
            'if [[ "${1:-}" == "-p" ]]; then\n'
            '  case "${2:-}" in\n' + "\n".join(lines) + "\n    *) exit 1 ;;\n"
            "  esac\n"
            "  exit 0\n"
            "fi\n"
        )
    ps_body = f"{cases}cat <<'EOF'\n{ps_output}\nEOF"
    return _env_with_tools(tmp_path, ps_body, gnu_ln=_find_gnu_ln())


def _run_mode(mode: str, target, defaults, *flags, env=None):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *flags, mode, str(target), str(defaults)],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )


def _fill(target, defaults, *flags, env=None):
    return _run_mode("--fill", target, defaults, *flags, env=env)


def _seed(target, defaults, *flags, env=None):
    return _run_mode("--seed-missing", target, defaults, *flags, env=env)


@pytest.mark.parametrize("path", TRACKED, ids=lambda p: p.name)
def test_tracked_files_hold_only_allowed_keys_and_values(path):
    assert validation_errors(json.loads(path.read_text())) == set()


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"deviceHosts": []}, {"deviceHosts"}),
        ({"defaultModelSelection": {"apiToken": "x", "instanceId": "codex"}}, {"apiToken"}),
        (
            {"defaultModelSelection": {"instanceId": "https://internal.example"}},
            {"defaultModelSelection.instanceId"},
        ),
        (
            {"defaultModelSelection": {"instanceId": "custom-corp-instance"}},
            {"defaultModelSelection.instanceId"},
        ),
        (
            {
                "defaultModelSelection": {
                    "instanceId": "codex",
                    "model": "https://internal.example/model",
                }
            },
            {"defaultModelSelection.model"},
        ),
        (
            {
                "defaultModelSelection": {
                    "instanceId": "codex",
                    "model": "private-codename",
                }
            },
            {"defaultModelSelection.model"},
        ),
        (
            {
                "defaultModelSelection": {
                    "instanceId": "codex",
                    "options": [{"id": "baseUrl", "value": "https://internal.example"}],
                }
            },
            {"defaultModelSelection.options.baseUrl"},
        ),
        (
            {
                "defaultModelSelection": {
                    "instanceId": "codex",
                    "options": [{"id": "reasoningEffort", "value": "https://internal.example"}],
                }
            },
            {"defaultModelSelection.options.reasoningEffort.value"},
        ),
        (
            {
                "defaultModelSelection": {
                    "instanceId": "codex",
                    "options": [{"id": "serviceTier", "value": 123}],
                }
            },
            {"defaultModelSelection.options.serviceTier.value"},
        ),
        (
            {"defaultModelSelection": {"instanceId": "codex", "options": ["bad"]}},
            {"defaultModelSelection.options"},
        ),
        (
            {"favorites": [{"provider": "private-proxy", "model": "gpt-6.3-astra"}]},
            {"favorites"},
        ),
        (
            {"favorites": [{"provider": "codex", "model": "https://internal.example/model"}]},
            {"favorites"},
        ),
        (
            {"favorites": [{"provider": "codex", "model": "private-codename"}]},
            {"favorites"},
        ),
        (
            {"agentFeedback": {"mode": "https://example.invalid"}},
            {"agentFeedback.mode"},
        ),
    ],
)
def test_allowlist_rejects_forbidden_keys_and_values(payload, expected):
    assert expected <= validation_errors(payload)


@pytest.mark.parametrize("path", TRACKED, ids=lambda p: p.name)
def test_new_host_gets_tracked_keys_and_second_run_is_a_no_op(tmp_path, path):
    env = _env_with_ps(tmp_path, "/bin/bash")
    target = tmp_path / ".t3/userdata" / path.name
    _seed(target, path, env=env)
    assert json.loads(target.read_text()) == json.loads(path.read_text())
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    before = target.stat()
    _seed(target, path, env=env)
    after = target.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_seed_missing_leaves_existing_file_untouched_even_when_t3_stopped(tmp_path):
    env = _env_with_ps(tmp_path, "/bin/bash")
    target = tmp_path / "settings.json"
    original = '{"deviceHosts": [{"name": "example"}]}\n'
    target.write_text(original)
    before = target.stat()
    _seed(target, DATA / "settings.json", env=env)
    after = target.stat()
    assert target.read_text() == original
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_seed_missing_file_uses_atomic_no_clobber_and_runs_while_t3_is_running(tmp_path):
    target = tmp_path / ".t3/userdata/settings.json"
    env = _env_with_ps(
        tmp_path, "/Applications/T3 Code (Nightly).app/Contents/MacOS/T3 Code (Nightly)"
    )
    _seed(target, DATA / "settings.json", env=env)
    assert json.loads(target.read_text()) == json.loads((DATA / "settings.json").read_text())


def test_seed_does_not_clobber_concurrently_created_file(tmp_path):
    target = tmp_path / ".t3/userdata/settings.json"
    concurrent_body = '{"concurrent": true}\n'
    # Simulate T3 creating the target file between existence check and os.link.
    runner = (
        "import os, pathlib, runpy, sys\n"
        f"body = {concurrent_body!r}\n"
        "def fake_link(src, dst, *, follow_symlinks=True):\n"
        "    pathlib.Path(dst).write_text(body)\n"
        "    raise FileExistsError(17, 'File exists', str(dst))\n"
        "os.link = fake_link\n"
        "sys.argv = [sys.argv[1], *sys.argv[2:]]\n"
        "runpy.run_path(sys.argv[0], run_name='__main__')\n"
    )
    res = subprocess.run(
        [
            sys.executable,
            "-c",
            runner,
            str(SCRIPT),
            "--seed-missing",
            str(target),
            str(DATA / "settings.json"),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "appeared concurrently" in res.stderr
    assert target.read_text() == concurrent_body
    leftovers = [p.name for p in target.parent.iterdir()]
    assert leftovers == ["settings.json"]


def test_seed_does_not_redirect_through_concurrent_symlink_to_dir(tmp_path):
    victim_dir = tmp_path / "victim"
    victim_dir.mkdir()
    target = tmp_path / ".t3/userdata/settings.json"
    # Simulate a symlink-to-directory appearing between existence check and os.link.
    runner = (
        "import os, runpy, sys\n"
        f"victim = {str(victim_dir)!r}\n"
        "real_link = os.link\n"
        "def fake_link(src, dst, *, follow_symlinks=True):\n"
        "    os.symlink(victim, dst)\n"
        "    return real_link(src, dst, follow_symlinks=follow_symlinks)\n"
        "os.link = fake_link\n"
        "sys.argv = [sys.argv[1], *sys.argv[2:]]\n"
        "runpy.run_path(sys.argv[0], run_name='__main__')\n"
    )
    res = subprocess.run(
        [
            sys.executable,
            "-c",
            runner,
            str(SCRIPT),
            "--seed-missing",
            str(target),
            str(DATA / "settings.json"),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "appeared concurrently" in res.stderr
    assert target.is_symlink()
    assert list(victim_dir.iterdir()) == []


def test_app_changes_and_untracked_keys_survive_when_t3_stopped(tmp_path):
    env = _env_with_ps(
        tmp_path,
        "\n".join(
            [
                "/bin/bash",
                "pi PI_SKIP_VERSION_CHECK=1 T3CODE_DESKTOP_HOST_SCOPE=abc123",
                "npm exec rea-agents mcp T3_ACP_MCP_ENTRYPOINT=/Applications/T3 Code (Nightly).app/Contents/Resources/app.asar/apps/server/dist/bin.mjs",
            ]
        ),
    )
    target = tmp_path / "settings.json"
    live = {"idleCompaction": "off", "deviceHosts": [{"name": "example"}]}
    target.write_text(json.dumps(live))
    _fill(target, DATA / "settings.json", env=env)
    expected = json.loads((DATA / "settings.json").read_text()) | live
    assert json.loads(target.read_text()) == expected


def test_existing_file_fill_skips_when_ps_exits_1(tmp_path):
    env = _env_with_tools(tmp_path, "exit 1", gnu_ln=_find_gnu_ln())
    target = tmp_path / "settings.json"
    original = '{"deviceHosts": [{"name": "example"}]}\n'
    target.write_text(original)
    before = target.stat()
    res = _fill(target, DATA / "settings.json", env=env)
    after = target.stat()
    assert "process check failed" in res.stderr
    assert target.read_text() == original
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


@pytest.mark.parametrize(
    "ps_line",
    [
        "/Applications/T3 Code (Nightly).app/Contents/MacOS/T3 Code (Nightly)",
        "/Applications/T3 Code.app/Contents/MacOS/T3 Code",
        "/nix/store/abc-t3-code-0.1/bin/t3 serve --host 127.0.0.1 --port 3773",
        "/usr/bin/node /opt/t3/apps/server/dist/bin.mjs --bootstrap-fd 3",
        "/usr/bin/t3code",
        "t3",
        "t3 serve",
        "t3 --no-browser",
        "node /opt/app/node_modules/.bin/t3",
        "/usr/bin/node /opt/app/node_modules/.bin/t3 serve",
        "node --enable-source-maps /opt/app/node_modules/.bin/t3 serve",
        "node node_modules/.bin/t3 --no-browser",
    ],
)
def test_existing_file_fill_skips_when_t3_process_is_running(tmp_path, ps_line):
    env = _env_with_ps(tmp_path, ps_line)
    target = tmp_path / "settings.json"
    original = '{"deviceHosts": [{"name": "example"}]}\n'
    target.write_text(original)
    before = target.stat()
    res = _fill(target, DATA / "settings.json", env=env)
    after = target.stat()
    assert "T3 Code is running" in res.stderr
    assert target.read_text() == original
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


@pytest.mark.parametrize(
    "args",
    [
        "/nix/store/abc-t3-code-0.1/bin/t3 serve --host 127.0.0.1 --port 3773",
        "t3",
        "t3 --no-browser",
        "node /opt/app/node_modules/.bin/t3",
    ],
)
def test_existing_file_fill_skips_when_server_runtime_pid_is_t3(tmp_path, args):
    pid = os.getpid()
    env = _env_with_ps(tmp_path, "/bin/bash", pid_map={pid: args})
    (tmp_path / "server-runtime.json").write_text(json.dumps({"pid": pid}))
    target = tmp_path / "settings.json"
    original = '{"deviceHosts": [{"name": "example"}]}\n'
    target.write_text(original)
    res = _fill(target, DATA / "settings.json", env=env)
    assert "T3 Code is running" in res.stderr
    assert target.read_text() == original


def test_existing_file_fill_proceeds_when_server_runtime_pid_is_stale(tmp_path):
    pid = os.getpid()
    env = _env_with_ps(
        tmp_path,
        "/bin/bash",
        pid_map={pid: "/usr/bin/sleep 60"},
    )
    (tmp_path / "server-runtime.json").write_text(json.dumps({"pid": pid}))
    target = tmp_path / "settings.json"
    live = {"deviceHosts": [{"name": "example"}]}
    target.write_text(json.dumps(live))
    res = _fill(target, DATA / "settings.json", env=env)
    assert "T3 Code is running" not in res.stderr
    expected = json.loads((DATA / "settings.json").read_text()) | live
    assert json.loads(target.read_text()) == expected


def test_symlinks_are_skipped_immediately_without_locking_or_replacing(tmp_path):
    env = _env_with_ps(tmp_path, "/bin/bash")
    defaults = DATA / "settings.json"

    # 1. Read-only symlink (simulates a Nix store symlink).
    ro_dir = tmp_path / "ro-store"
    ro_dir.mkdir()
    ro_file = ro_dir / "settings.json"
    ro_file.write_text(defaults.read_text())
    ro_file.chmod(0o444)
    ro_dir.chmod(0o555)
    try:
        link_ro = tmp_path / "ro-link.json"
        link_ro.symlink_to(ro_file)
        start = time.monotonic()
        res = _fill(link_ro, defaults, env=env)
        elapsed = time.monotonic() - start
        assert elapsed < 2.0
        assert "symlink" in res.stderr
        assert link_ro.is_symlink()
        assert link_ro.resolve() == ro_file.resolve()
        assert not (ro_dir / "settings.json.lock").exists()
    finally:
        ro_dir.chmod(0o755)
        ro_file.chmod(0o644)

    # 2. Writable symlink whose target already contains all tracked keys.
    writable_target = tmp_path / "writable-target.json"
    writable_target.write_text(defaults.read_text())
    link_rw = tmp_path / "rw-link.json"
    link_rw.symlink_to(writable_target)
    start = time.monotonic()
    res = _fill(link_rw, defaults, env=env)
    assert (time.monotonic() - start) < 2.0
    assert "symlink" in res.stderr
    assert link_rw.is_symlink()
    assert link_rw.resolve() == writable_target.resolve()

    # 3. Broken symlink.
    link_broken = tmp_path / "broken-link.json"
    link_broken.symlink_to(tmp_path / "does-not-exist.json")
    res = _fill(link_broken, defaults, env=env)
    assert "symlink" in res.stderr
    assert link_broken.is_symlink()


@pytest.mark.parametrize("content", ["", "{broken", "[]", '{"a": 1} {"b": 2}'])
def test_broken_live_file_is_left_untouched(tmp_path, content):
    env = _env_with_ps(tmp_path, "/bin/bash")
    target = tmp_path / "settings.json"
    target.write_text(content)
    _fill(target, DATA / "settings.json", env=env)
    assert target.read_text() == content
    assert [p.name for p in tmp_path.iterdir() if p.name != "stub-bin"] == ["settings.json"]


def test_existing_file_fill_skips_when_ps_unavailable(tmp_path):
    target = tmp_path / "settings.json"
    original = '{"deviceHosts": [{"name": "example"}]}\n'
    target.write_text(original)
    runner = (
        "import os, runpy, shutil, sys\n"
        "shutil.which = lambda _name: None\n"
        "os.access = lambda _path, _mode: False\n"
        "sys.argv = [sys.argv[1], *sys.argv[2:]]\n"
        "runpy.run_path(sys.argv[0], run_name='__main__')\n"
    )
    res = subprocess.run(
        [
            sys.executable,
            "-c",
            runner,
            str(SCRIPT),
            "--fill",
            str(target),
            str(DATA / "settings.json"),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "ps unavailable" in res.stderr
    assert target.read_text() == original


def test_dry_run_writes_nothing(tmp_path):
    target = tmp_path / "missing/settings.json"
    res = _seed(target, DATA / "settings.json", "--dry-run")
    assert "Would sync writable JSON settings" in res.stdout
    assert not target.parent.exists()


def _eval_hosts_with_nix() -> dict:
    expr = """
let
  f = builtins.getFlake ("git+file://" + toString ./.);
  act = name: f.homeConfigurations.${name}.config.home.activation;
  pkgsOf = name: map (p: p.name or "") f.homeConfigurations.${name}.config.home.packages;
  cloud = act "ervinadrian@cloudtop";
  aslan = act "ervin@aslan";
  hp = act "ervin@hp";
  lenovo = act "ervin@lenovo";
  darwinMac = f.darwinConfigurations."macbook-apple-silicon".config.home-manager.users.ervin.home.activation;
  darwinMacPkgs = map (p: p.name or "") f.darwinConfigurations."macbook-apple-silicon".config.home-manager.users.ervin.home.packages;
  homeMac = act "ervin@macbook-apple-silicon";
  entry = a: pkgNames: {
    has = builtins.hasAttr "syncT3Settings" a;
    data = if builtins.hasAttr "syncT3Settings" a then a.syncT3Settings.data else "";
    drvs = if builtins.hasAttr "syncT3Settings" a
      then builtins.attrNames (builtins.getContext a.syncT3Settings.data)
      else [];
    hasMaint = builtins.elem "sync-t3-settings" pkgNames;
    hasGoogleApi = builtins.elem "pi-google-api" pkgNames;
  };
in {
  cloudtop = entry cloud (pkgsOf "ervinadrian@cloudtop");
  aslan = entry aslan (pkgsOf "ervin@aslan");
  hp = entry hp (pkgsOf "ervin@hp");
  lenovo = entry lenovo (pkgsOf "ervin@lenovo");
  darwinMac = entry darwinMac darwinMacPkgs;
  homeMac = entry homeMac (pkgsOf "ervin@macbook-apple-silicon");
}
"""
    proc = subprocess.run(
        ["nix", "eval", "--json", "--impure", "--expr", expr],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(proc.stdout)


def test_evaluated_host_activation_with_nix():
    if shutil.which("nix") is None:
        _missing_tool("nix CLI not installed")

    hosts = _eval_hosts_with_nix()

    assert not hosts["cloudtop"]["has"]
    assert not hosts["cloudtop"]["hasMaint"]
    assert not hosts["cloudtop"]["hasGoogleApi"]

    for linux_host in ("aslan", "hp", "lenovo"):
        assert hosts[linux_host]["has"], linux_host
        assert hosts[linux_host]["hasMaint"], linux_host
        assert hosts[linux_host]["hasGoogleApi"], linux_host
        assert "--seed-missing" in hosts[linux_host]["data"], linux_host
        assert "--fill" not in hosts[linux_host]["data"], linux_host
        assert "settings.json" in hosts[linux_host]["data"], linux_host
        assert "client-settings.json" not in hosts[linux_host]["data"], linux_host

    for mac_host in ("darwinMac", "homeMac"):
        assert hosts[mac_host]["has"], mac_host
        assert hosts[mac_host]["hasMaint"], mac_host
        assert hosts[mac_host]["hasGoogleApi"], mac_host
        assert "--seed-missing" in hosts[mac_host]["data"], mac_host
        assert "--fill" not in hosts[mac_host]["data"], mac_host
        assert "/Users/ervin/.t3/userdata/settings.json" in hosts[mac_host]["data"], mac_host
        assert (
            "/Users/ervin/.t3/userdata/client-settings.json" in hosts[mac_host]["data"]
        ), mac_host

    def drv_json_by_name(drvs: list[str]) -> dict[str, dict]:
        t3_drvs = [
            d
            for d in drvs
            if d.endswith(("-t3-settings.json.drv", "-t3-client-settings.json.drv"))
        ]
        shown = subprocess.run(
            ["nix", "derivation", "show", *t3_drvs],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        raw = json.loads(shown.stdout)
        # Support both nix derivation show v1 (dict keyed by drv path) and v4 (derivations dict).
        items = raw.get("derivations", raw)
        return {
            info["name"]: json.loads(info.get("structuredAttrs", info.get("env", {}))["text"])
            for info in items.values()
        }

    shared = json.loads((DATA / "settings.json").read_text())
    aslan_only = json.loads((DATA / "settings-aslan.json").read_text())
    mac_only = json.loads((DATA / "settings-macbook.json").read_text())
    client = json.loads((DATA / "client-settings.json").read_text())

    assert drv_json_by_name(hosts["aslan"]["drvs"]) == {"t3-settings.json": shared | aslan_only}
    assert drv_json_by_name(hosts["lenovo"]["drvs"]) == {"t3-settings.json": shared}
    assert drv_json_by_name(hosts["hp"]["drvs"]) == {"t3-settings.json": shared}
    assert drv_json_by_name(hosts["darwinMac"]["drvs"]) == {
        "t3-settings.json": shared | mac_only,
        "t3-client-settings.json": client,
    }
    assert drv_json_by_name(hosts["homeMac"]["drvs"]) == {
        "t3-settings.json": shared | mac_only,
        "t3-client-settings.json": client,
    }


def test_activation_continues_when_userdata_is_a_regular_file_with_nix(tmp_path):
    if shutil.which("nix") is None:
        _missing_tool("nix CLI not installed")

    # Build only for the platform of this host.
    if sys.platform == "darwin":
        host, userdata = "darwinMac", "/Users/ervin/.t3/userdata"
        names = ["settings.json", "client-settings.json"]
    else:
        host, userdata = "aslan", "/home/ervin/.t3/userdata"
        names = ["settings.json"]

    entry = _eval_hosts_with_nix()[host]
    for drv in entry["drvs"]:
        subprocess.run(["nix", "build", "--no-link", f"{drv}^*"], cwd=REPO_ROOT, check=True)

    fake_userdata = tmp_path / ".t3/userdata"
    fake_userdata.parent.mkdir(parents=True)
    fake_userdata.write_text("not a directory\n")

    patched = entry["data"].replace(userdata, str(fake_userdata))
    # Never run the script against the real userdata directory.
    assert str(fake_userdata) in patched
    assert userdata not in patched
    # Activation runs under Nix bash; macOS /bin/bash 3.2 lacks `[[ -v`.
    wrapper = re.search(r"/nix/store/\S+/bin/sync-writable-json", patched).group()
    nix_bash = Path(wrapper).read_text().splitlines()[0].removeprefix("#!")
    res = subprocess.run(
        [nix_bash, "-euo", "pipefail", "-c", patched],
        capture_output=True,
        text=True,
        env=os.environ | {"HOME": str(tmp_path)},
    )
    assert res.returncode == 0, res.stderr
    for name in names:
        assert f"skipped {name}" in res.stderr
    assert fake_userdata.read_text() == "not a directory\n"
