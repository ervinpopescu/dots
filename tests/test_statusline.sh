#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

chezmoi -S "$REPO_ROOT" execute-template \
  --override-data '{"is_linux":true}' \
  --file "$REPO_ROOT/dot_claude/executable_statusline.sh.tmpl" > "$TMP_DIR/statusline.sh"
chmod +x "$TMP_DIR/statusline.sh"

# Stub stat so transcript birth time (%W) is unavailable (0) and JSONL fallback is exercised.
mkdir -p "$TMP_DIR/bin"
cat > "$TMP_DIR/bin/stat" <<'EOF'
#!/bin/sh
if [ "${1:-}" = "-c" ] && [ "${2:-}" = "%W" ]; then
  echo "0"
  exit 0
fi
exec /usr/bin/stat "$@"
EOF
chmod +x "$TMP_DIR/bin/stat"

# Prepare a real git repo and a directory containing literal '\n' to verify printf "%s" safety.
WORK_REPO="$TMP_DIR/home/alice2/work/repo\\ndir"
mkdir -p "$TMP_DIR/home/alice" "$WORK_REPO"
git init -q -b 'feat/statusline-test' "$WORK_REPO"
git -C "$WORK_REPO" -c user.name=test -c user.email=test@example.invalid -c commit.gpgsign=false commit --allow-empty -qm init

# Create transcript JSONL started 95 minutes ago.
TRANSCRIPT="$TMP_DIR/transcript.jsonl"
START_ISO="$(date -u -d '95 minutes ago' '+%Y-%m-%dT%H:%M:%SZ')"
printf '{"type":"system","timestamp":"%s"}\n' "$START_ISO" > "$TRANSCRIPT"

RESET_ISO="2026-11-29T18:30:00.123Z"
EXPECTED_RESET="$(date -d "$RESET_ISO" '+%H:%M (%Z)')"

PAYLOAD="$(jq -cn \
  --arg cwd "$WORK_REPO" \
  --arg transcript "$TRANSCRIPT" \
  --arg reset_at "$RESET_ISO" \
  '{
    model: { display_name: "Sonnet" },
    rate_limits: { five_hour: { used_percentage: 25, resets_at: $reset_at } },
    context_window: { used_percentage: 40 },
    transcript_path: $transcript,
    cwd: $cwd
  }')"

OUTPUT="$(HOME="$TMP_DIR/home/alice" PATH="$TMP_DIR/bin:$PATH" bash "$TMP_DIR/statusline.sh" <<< "$PAYLOAD")"
STRIPPED="$(printf '%s' "$OUTPUT" | sed -E $'s/\x1b\\[[0-9;]*m//g')"

# 1. Linux reset time parsed properly
grep -Fq "resets $EXPECTED_RESET" <<< "$STRIPPED"

# 2. Elapsed time uses transcript start timestamp (~1h35m, not pinned to 0m)
grep -Eq '1h3[45]m' <<< "$STRIPPED"

# 3. --no-optional-locks before rev-parse allows git branch detection, and \n in path is not unescaped
grep -Fq 'feat/statusline-test' <<< "$STRIPPED"
grep -Fq 'repo\ndir' <<< "$STRIPPED"
[ "$(printf '%s\n' "$STRIPPED" | wc -l)" -eq 1 ]

# 4. $HOME sibling prefix (/home/alice2/...) is NOT rewritten to ~ or ~2/...
if grep -Eq -- '(^|\| )~' <<< "$STRIPPED"; then
  echo "FAIL: HOME sibling prefix was rewritten to ~ in: $STRIPPED" >&2
  exit 1
fi
if ! grep -Fq -- '/h/a/w/repo\ndir' <<< "$STRIPPED"; then
  printf "FAIL: expected kept parent path '/h/a/w/repo\\\\ndir' in: %s\n" "$STRIPPED" >&2
  exit 1
fi

# 5. Also verify numeric Unix epoch reset_at on Linux
RESET_EPOCH=1795977000
EXPECTED_EPOCH_RESET="$(date -d "@$RESET_EPOCH" '+%H:%M (%Z)')"
PAYLOAD_EPOCH="$(jq -cn \
  --arg cwd "$TMP_DIR/home/alice/dots" \
  --argjson reset_at "$RESET_EPOCH" \
  '{
    model: { display_name: "Sonnet" },
    rate_limits: { five_hour: { used_percentage: 10, resets_at: $reset_at } },
    cwd: $cwd
  }')"
mkdir -p "$TMP_DIR/home/alice/dots"
OUTPUT_EPOCH="$(HOME="$TMP_DIR/home/alice" bash "$TMP_DIR/statusline.sh" <<< "$PAYLOAD_EPOCH")"
STRIPPED_EPOCH="$(printf '%s' "$OUTPUT_EPOCH" | sed -E $'s/\x1b\\[[0-9;]*m//g')"
grep -Fq "resets $EXPECTED_EPOCH_RESET" <<< "$STRIPPED_EPOCH"
# shellcheck disable=SC2088
grep -Fq '~/dots' <<< "$STRIPPED_EPOCH"

echo "PASS: statusline tests"
