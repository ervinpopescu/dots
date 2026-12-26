#!/usr/bin/env bash
# Checks that the installed no-mistakes is at most MAX_BEHIND stable releases
# older than the latest stable GitHub release. Prereleases are ignored when
# counting, so a prerelease install newer than the latest stable passes.
#
# An installed version with a suffix (vX.Y.Z-rc.N, vX.Y.Z-dev, ...) is
# compared as a semver prerelease: older than stable vX.Y.Z, newer than every
# earlier stable. For a dev build that is conservative by at most one release.
#
# The latest stable release (/releases/latest) is the anchor; older stable
# releases are found by paging through /releases, because upstream publishes
# many prereleases between stable ones.
#
# Exit codes: 0 ok, 1 too old or not installed, 3 could not verify (version
# output not parseable, offline, GitHub API rate limit, version not placed).
# Usage: check_no_mistakes_version.sh [MAX_BEHIND]
# Tests: python3 -m unittest -v (in this directory; fakes no-mistakes and curl)
set -euo pipefail

MAX_BEHIND="${1:-3}"
REPO="kunchenguid/no-mistakes"
# Fall back to the default install locations without shadowing the caller's
# PATH.
export PATH="$PATH:$HOME/.local/bin:$HOME/.no-mistakes/bin"

if ! command -v no-mistakes >/dev/null 2>&1; then
  echo "no-mistakes is not installed. Install it from its GitHub releases: https://kunchenguid.github.io/no-mistakes/start-here/installation/" >&2
  exit 1
fi

# `|| true` keeps a failing command or a non-matching grep from tripping
# pipefail, so an unparseable version reaches the exit 3 path below.
version_output="$(no-mistakes --version 2>/dev/null || true)"
installed="$(printf '%s\n' "$version_output" |
  grep -oE 'v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?' | head -n 1 || true)"
if [ -z "$installed" ]; then
  echo "Could not parse 'no-mistakes --version' output: ${version_output:-<empty>}" >&2
  exit 3
fi

exec python3 - "$installed" "$MAX_BEHIND" "$REPO" <<'PY'
import json, re, subprocess, sys

installed, max_behind, repo = sys.argv[1], int(sys.argv[2]), sys.argv[3]
API = f"https://api.github.com/repos/{repo}"
PER_PAGE = 100
MAX_PAGES = 10

VERSION = re.compile(r"v(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?")
STABLE = re.compile(r"v\d+\.\d+\.\d+")


def key(tag):
    # (major, minor, patch, 0 for a prerelease or 1 for a stable release)
    major, minor, patch, pre = VERSION.fullmatch(tag).groups()
    return (int(major), int(minor), int(patch), 0 if pre else 1)


def unverified(message):
    print(message, file=sys.stderr)
    sys.exit(3)


def api_error(payload):
    message = payload.get("message", payload) if isinstance(payload, dict) else payload
    unverified(f"GitHub API error: {message}")


def fetch(path):
    try:
        out = subprocess.run(
            ["curl", "-sSL", "-w", "\n%{http_code}", "--max-time", "15", API + path],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        out = None
    if out is None or out.returncode != 0:
        unverified(f"Could not reach the GitHub releases API to verify {installed}.")
    body, sep, code_text = out.stdout.rpartition("\n")
    code_text = code_text.strip()
    if not sep or not code_text.isdigit():
        unverified("Unexpected GitHub API response.")
    status = int(code_text)
    if status >= 400:
        try:
            payload = json.loads(body)
        except ValueError:
            payload = None
        if isinstance(payload, dict) and payload.get("message"):
            api_error(payload)
        unverified(f"GitHub API error: HTTP {status}")
    if status < 200 or status >= 300:
        unverified(f"Unexpected GitHub API response (HTTP {status}).")
    try:
        return json.loads(body)
    except ValueError:
        unverified("Unexpected GitHub API response.")


latest_release = fetch("/releases/latest")
latest = latest_release.get("tag_name") if isinstance(latest_release, dict) else None
if not isinstance(latest, str) or not STABLE.fullmatch(latest):
    api_error(latest_release)

if key(installed) >= key(latest):
    print(f"no-mistakes {installed} ok (0 stable releases behind latest stable {latest}).")
    sys.exit(0)

# Releases are listed newest first. Collect stable tags newer than the
# install until a stable tag at or below it shows up (the install is placed),
# the list ends, or more than max_behind were found (too old either way).
newer = {latest}
for page in range(1, MAX_PAGES + 1):
    releases = fetch(f"/releases?per_page={PER_PAGE}&page={page}")
    if not isinstance(releases, list):
        api_error(releases)
    placed = len(releases) < PER_PAGE
    for release in releases:
        if not isinstance(release, dict) or release.get("prerelease") or release.get("draft"):
            continue
        tag = release.get("tag_name")
        if not isinstance(tag, str) or not STABLE.fullmatch(tag):
            continue
        if key(tag) > key(installed):
            newer.add(tag)
        else:
            placed = True
    if placed or len(newer) > max_behind:
        break
else:
    unverified(
        f"Could not place {installed} among the newest "
        f"{PER_PAGE * MAX_PAGES} releases."
    )

if len(newer) > max_behind:
    count = str(len(newer)) if placed else f"at least {len(newer)}"
    print(
        f"no-mistakes {installed} is {count} stable releases behind "
        f"{latest} (max {max_behind}). Run: no-mistakes update",
        file=sys.stderr,
    )
    sys.exit(1)
print(f"no-mistakes {installed} ok ({len(newer)} stable releases behind latest stable {latest}).")
PY
