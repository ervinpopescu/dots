#!/bin/bash

# Configuration via environment variables
ARCHNET_BT_MAC="${ARCHNET_BT_MAC:?ARCHNET_BT_MAC must be set}"
ARCHNET_SSH_HOST="${ARCHNET_SSH_HOST:?ARCHNET_SSH_HOST must be set}"
ARCHNET_SSH_PORT="${ARCHNET_SSH_PORT:-22}"
ARCHNET_SSH_USER="${ARCHNET_SSH_USER:-$USER}"
ARCHNET_IP="${ARCHNET_IP:-$ARCHNET_SSH_HOST}"
ARCHNET_SSH_KEY="${ARCHNET_SSH_KEY:-}"

# Dependency checks
for cmd in ping ssh bluetoothctl; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Error: Required command '$cmd' not found." >&2
    exit 1
  fi
done

ssh_opts=(-p "$ARCHNET_SSH_PORT")
if [ -n "$ARCHNET_SSH_KEY" ]; then
  ssh_opts+=(-i "$ARCHNET_SSH_KEY")
fi

if ping "$ARCHNET_IP" -c 3 -W 5 &>/dev/null; then
  printf "Starting bluetooth connection to 'archnet'...\n"
  ssh "${ssh_opts[@]}" "$ARCHNET_SSH_USER@$ARCHNET_SSH_HOST" "sudo -n start_music.sh"
  sleep 2

  if ! bluetoothctl info "$ARCHNET_BT_MAC" | grep -q 'Connected: yes'; then
    bluetoothctl connect "$ARCHNET_BT_MAC" &>/dev/null
    printf "Connected!\n"
  else
    printf "Already connected!\n"
  fi
else
  printf "Stopping bluetooth connection to 'archnet'...\n"
  ssh "${ssh_opts[@]}" "$ARCHNET_SSH_USER@$ARCHNET_SSH_HOST" "sudo -n stop_music.sh"
fi
