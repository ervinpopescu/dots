"""Tracked T3 Code preferences: allowlist and activation behaviour."""

import json
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA = REPO_ROOT / "nix/data/t3"
SCRIPT = REPO_ROOT / "nix/scripts/sync-writable-json.sh"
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
threadGroupsEnabled threadPopoutWindowsEnabled timestampFormat
toolCallVisibility usageHistoryRetentionDays usageLimitsShowUsed wordWrap
""".split()
)
# Objects may only hold these keys, at any depth.
ALLOWED_NESTED = {"mode", "instanceId", "model", "options", "id", "value", "provider"}


def nested_keys(value):
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from nested_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from nested_keys(child)


def forbidden(settings):
    bad = set(settings) - ALLOWED
    for value in settings.values():
        bad |= set(nested_keys(value)) - ALLOWED_NESTED
    return bad


@pytest.mark.parametrize("path", TRACKED, ids=lambda p: p.name)
def test_tracked_files_hold_only_allowed_keys(path):
    assert forbidden(json.loads(path.read_text())) == set()


def test_allowlist_rejects_forbidden_keys():
    assert forbidden({"deviceHosts": []}) == {"deviceHosts"}
    assert forbidden({"defaultModelSelection": {"apiToken": "x"}}) == {"apiToken"}


def fill(target, defaults, *flags):
    subprocess.run(
        ["bash", str(SCRIPT), *flags, "--fill", str(target), str(defaults)],
        check=True,
        capture_output=True,
    )


@pytest.mark.parametrize("path", TRACKED, ids=lambda p: p.name)
def test_new_host_gets_tracked_keys_and_second_run_is_a_no_op(tmp_path, path):
    target = tmp_path / ".t3/userdata" / path.name
    fill(target, path)
    assert json.loads(target.read_text()) == json.loads(path.read_text())
    before = target.stat()
    fill(target, path)
    after = target.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_app_changes_and_untracked_keys_survive(tmp_path):
    target = tmp_path / "settings.json"
    live = {"idleCompaction": "off", "deviceHosts": [{"name": "example"}]}
    target.write_text(json.dumps(live))
    fill(target, DATA / "settings.json")
    expected = json.loads((DATA / "settings.json").read_text()) | live
    assert json.loads(target.read_text()) == expected


@pytest.mark.parametrize("content", ["", "{broken", "[]", '{"a": 1} {"b": 2}'])
def test_broken_live_file_is_left_untouched(tmp_path, content):
    target = tmp_path / "settings.json"
    target.write_text(content)
    fill(target, DATA / "settings.json")
    assert target.read_text() == content
    assert list(tmp_path.iterdir()) == [target]


def test_dry_run_writes_nothing(tmp_path):
    target = tmp_path / "settings.json"
    fill(target, DATA / "settings.json", "--dry-run")
    assert not target.exists()


def test_both_flake_module_lists_import_the_module():
    assert (REPO_ROOT / "flake.nix").read_text().count("./nix/home/profiles/t3.nix") == 2
