#!/usr/bin/env bash
set -euo pipefail

EXPECTED_NAME="${EXPECTED_NAME:-ervinpopescu}"
EXPECTED_EMAIL="${EXPECTED_EMAIL:-ervin.popescu10@gmail.com}"
MAX_LINE_LEN="${MAX_LINE_LEN:-72}"

usage() {
  cat <<'EOF'
Usage: verify-commit-hygiene.sh <base-ref> [expected-tree-or-ref]

Validates every commit in <base-ref>..HEAD for:
  - Author and committer identity (ervinpopescu <ervin.popescu10@gmail.com>)
  - Valid SSH/GPG signature (%G? == G)
  - Conventional Commit subject with no leftover fixup!/squash!/amend! prefix
  - Every subject and body line <= 72 characters
  - Zero Unicode em dashes or en dashes
  - Zero Co-authored-by: trailers

When [expected-tree-or-ref] is provided, also verifies zero tree drift
between <expected-tree-or-ref> and HEAD.
EOF
}

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  usage
  exit 0
fi

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
  usage >&2
  exit 2
fi

BASE_REF="$1"
EXPECTED_TREE_REF="${2:-}"

if ! git rev-parse --git-dir >/dev/null 2>&1; then
  echo "FAIL: current directory is not a git repository." >&2
  exit 2
fi

if ! git rev-parse --verify "${BASE_REF}^{commit}" >/dev/null 2>&1; then
  echo "FAIL: invalid base commit ref: ${BASE_REF}" >&2
  exit 2
fi

if ! git rev-parse --verify HEAD >/dev/null 2>&1; then
  echo "FAIL: HEAD does not resolve to a valid commit." >&2
  exit 2
fi

if [ -n "$EXPECTED_TREE_REF" ]; then
  if ! git rev-parse --verify "${EXPECTED_TREE_REF}^{tree}" >/dev/null 2>&1; then
    echo "FAIL: invalid expected tree/ref: ${EXPECTED_TREE_REF}" >&2
    exit 2
  fi
fi

mapfile -t COMMITS < <(git rev-list --reverse "${BASE_REF}..HEAD")

if [ "${#COMMITS[@]}" -eq 0 ]; then
  echo "FAIL: commit range ${BASE_REF}..HEAD is empty." >&2
  exit 1
fi

sig_label() {
  case "$1" in
    G) echo "valid signature" ;;
    B) echo "bad signature" ;;
    U) echo "valid signature with unknown validity / untrusted signer" ;;
    X) echo "expired signature" ;;
    Y) echo "expired signing key" ;;
    R) echo "revoked signing key" ;;
    E) echo "signature check error (missing key or allowedSignersFile)" ;;
    N) echo "no signature" ;;
    *) echo "unknown signature status (${1})" ;;
  esac
}

overall_status=0
failed_commits=0

for sha in "${COMMITS[@]}"; do
  short_sha=$(git rev-parse --short "$sha")
  an=$(git show -s --format=%an "$sha")
  ae=$(git show -s --format=%ae "$sha")
  cn=$(git show -s --format=%cn "$sha")
  ce=$(git show -s --format=%ce "$sha")
  sig=$(git show -s --format=%G? "$sha")
  subject=$(git show -s --format=%s "$sha")

  reasons=()

  if [ "$an" != "$EXPECTED_NAME" ] || [ "$ae" != "$EXPECTED_EMAIL" ]; then
    reasons+=("author '${an} <${ae}>' does not match '${EXPECTED_NAME} <${EXPECTED_EMAIL}>'")
  fi

  if [ "$cn" != "$EXPECTED_NAME" ] || [ "$ce" != "$EXPECTED_EMAIL" ]; then
    reasons+=("committer '${cn} <${ce}>' does not match '${EXPECTED_NAME} <${EXPECTED_EMAIL}>'")
  fi

  if [ "$sig" != "G" ]; then
    reasons+=("signature status %G?='${sig}' ($(sig_label "$sig"))")
  fi

  msg_errors=$(
    git show -s --format=%B "$sha" | python3 -c '
import re
import sys

max_len = int(sys.argv[1])
raw = sys.stdin.read()
if not raw.strip("\r\n"):
    print("empty commit message")
    sys.exit(0)

lines = [line.rstrip("\r") for line in raw.rstrip("\n").split("\n")]
subject = lines[0]

if re.match(r"^(fixup|squash|amend)!\s*", subject):
    print("leftover autosquash prefix in subject")
elif not re.match(
    r"^(feat|fix|chore|docs|test|refactor|perf|ci|build|style|revert)(\([a-z0-9._/-]+\))?!?: .+",
    subject,
):
    print("subject is not a valid Conventional Commit")

for idx, line in enumerate(lines, start=1):
    if len(line) > max_len:
        print(f"line {idx} exceeds {max_len} chars ({len(line)} chars)")
    if "\u2014" in line or "\u2013" in line:
        print(f"line {idx} contains forbidden Unicode em/en dash")
    if re.match(r"^\s*co-authored-by:", line, re.IGNORECASE):
        print(f"line {idx} contains forbidden Co-authored-by trailer")
' "$MAX_LINE_LEN"
  )

  if [ -n "$msg_errors" ]; then
    while IFS= read -r err_line; do
      [ -n "$err_line" ] && reasons+=("$err_line")
    done <<<"$msg_errors"
  fi

  if [ "${#reasons[@]}" -eq 0 ]; then
    echo "PASS ${short_sha} ${subject}"
  else
    echo "FAIL ${short_sha} ${subject}"
    for reason in "${reasons[@]}"; do
      echo "  - ${reason}"
    done
    overall_status=1
    failed_commits=$((failed_commits + 1))
  fi
done

if [ -n "$EXPECTED_TREE_REF" ]; then
  if git diff --quiet "$EXPECTED_TREE_REF" HEAD; then
    echo "PASS tree-drift: HEAD matches ${EXPECTED_TREE_REF}"
  else
    echo "FAIL tree-drift: HEAD differs from ${EXPECTED_TREE_REF}"
    git diff --stat "$EXPECTED_TREE_REF" HEAD
    overall_status=1
  fi
fi

if [ "$overall_status" -eq 0 ]; then
  echo "PASS: all ${#COMMITS[@]} commit(s) in ${BASE_REF}..HEAD satisfy hygiene checks."
else
  echo "FAIL: ${failed_commits} of ${#COMMITS[@]} commit(s) or tree-drift check failed." >&2
fi

exit "$overall_status"
