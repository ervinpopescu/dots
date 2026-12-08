#!/bin/bash
# Multi-channel notification dispatcher: phone push (ntfy), email (SMTP), desktop.
# Configuration is read from $XDG_CONFIG_HOME/notify/config.env (~/.config/notify/config.env)

set -eo pipefail

CONFIG_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/notify/config.env"

# Defaults
NOTIFY_CHANNELS="${NOTIFY_CHANNELS:-ntfy}"
NTFY_SERVER="${NTFY_SERVER:-https://ntfy.sh}"
NTFY_TOPIC="${NTFY_TOPIC:-}"
NTFY_USER="${NTFY_USER:-}"
NTFY_PASS="${NTFY_PASS:-}"
NTFY_TOKEN="${NTFY_TOKEN:-}"
NOTIFY_EMAIL_TO="${NOTIFY_EMAIL_TO:-ervin.popescu10@gmail.com}"
SMTP_URL="${SMTP_URL:-smtp://smtp.gmail.com:587}"
SMTP_USER="${SMTP_USER:-ervin.popescu10@gmail.com}"
SMTP_PASS="${SMTP_PASS:-}"
SMTP_FROM="${SMTP_FROM:-ervin.popescu10@gmail.com}"

if [[ -f "$CONFIG_FILE" ]]; then
  # shellcheck source=/dev/null
  source "$CONFIG_FILE"
fi

LOCAL_CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}/notify/config.local.env"
if [[ -f "$LOCAL_CONFIG" ]]; then
  # shellcheck source=/dev/null
  source "$LOCAL_CONFIG"
fi

TITLE="System Notification"
MESSAGE=""
PRIORITY="high"
TAGS="warning"

while [[ $# -gt 0 ]]; do
  case "$1" in
    -t | --title)
      [[ $# -ge 2 ]] || {
        echo "notify-alert: $1 requires an argument" >&2
        exit 1
      }
      TITLE="$2"
      shift 2
      ;;
    -m | --message)
      [[ $# -ge 2 ]] || {
        echo "notify-alert: $1 requires an argument" >&2
        exit 1
      }
      MESSAGE="$2"
      shift 2
      ;;
    -p | --priority)
      [[ $# -ge 2 ]] || {
        echo "notify-alert: $1 requires an argument" >&2
        exit 1
      }
      PRIORITY="$2"
      shift 2
      ;;
    --tags)
      [[ $# -ge 2 ]] || {
        echo "notify-alert: $1 requires an argument" >&2
        exit 1
      }
      TAGS="$2"
      shift 2
      ;;
    *)
      if [[ -z "$MESSAGE" ]]; then
        MESSAGE="$1"
      fi
      shift
      ;;
  esac
done

# If message is still empty, read from stdin
if [[ -z "$MESSAGE" ]]; then
  MESSAGE=$(cat)
fi

if [[ -z "$MESSAGE" ]]; then
  echo "notify-alert: empty message" >&2
  exit 1
fi

_curl_escape() {
  local s="$1"
  s="${s//\\/\\\\}"
  s="${s//\"/\\\"}"
  printf '%s' "$s"
}

send_ntfy() {
  if [[ -z "$NTFY_TOPIC" ]]; then
    echo "notify-alert: NTFY_TOPIC not configured" >&2
    return 1
  fi

  local curl_cfg=""
  if [[ -n "$NTFY_TOKEN" ]]; then
    curl_cfg="header = \"Authorization: Bearer $(_curl_escape "$NTFY_TOKEN")\""
  elif [[ -n "$NTFY_USER" && -n "$NTFY_PASS" ]]; then
    curl_cfg="user = \"$(_curl_escape "$NTFY_USER"):$(_curl_escape "$NTFY_PASS")\""
  fi

  printf '%s\n' "$curl_cfg" | curl -fsSL \
    --connect-timeout 10 --max-time 30 \
    -K - \
    -H "Title: $TITLE" \
    -H "Priority: $PRIORITY" \
    -H "Tags: $TAGS" \
    -d "$MESSAGE" \
    "${NTFY_SERVER%/}/$NTFY_TOPIC" >/dev/null || {
    echo "notify-alert: failed to send ntfy notification to ${NTFY_SERVER%/}/$NTFY_TOPIC" >&2
    return 1
  }
}

send_email() {
  if [[ -z "$SMTP_PASS" ]]; then
    echo "notify-alert: SMTP_PASS is empty; skipping direct email" >&2
    return 1
  fi

  local email_tmp
  email_tmp=$(mktemp)
  trap 'rm -f -- "${email_tmp:-}"' RETURN EXIT
  cat <<EOF >"$email_tmp"
From: ${SMTP_FROM:-$SMTP_USER}
To: $NOTIFY_EMAIL_TO
Subject: $TITLE
Date: $(date -R)
Content-Type: text/plain; charset=utf-8

$MESSAGE
EOF

  local curl_cfg
  curl_cfg="user = \"$(_curl_escape "$SMTP_USER"):$(_curl_escape "$SMTP_PASS")\""

  local rc=0
  printf '%s\n' "$curl_cfg" | curl -fsSL --ssl-reqd \
    --connect-timeout 10 --max-time 30 \
    -K - \
    --url "$SMTP_URL" \
    --mail-from "${SMTP_FROM:-$SMTP_USER}" \
    --mail-rcpt "$NOTIFY_EMAIL_TO" \
    --upload-file "$email_tmp" >/dev/null || {
    echo "notify-alert: failed to send email via $SMTP_URL" >&2
    rc=1
  }
  rm -f -- "$email_tmp"
  email_tmp=
  trap - RETURN EXIT
  return "$rc"
}

send_desktop() {
  local sent=0
  if [[ -n "$DISPLAY" || -n "$WAYLAND_DISPLAY" ]]; then
    if command -v notify-send >/dev/null 2>&1; then
      if notify-send -u critical "$TITLE" "$MESSAGE" 2>/dev/null; then
        sent=1
      fi
    fi
    if [[ -x "$HOME/bin/alert.sh" ]]; then
      if "$HOME/bin/alert.sh" 2>/dev/null; then
        sent=1
      fi
    fi
  fi
  if [[ "$sent" -eq 0 ]]; then
    echo "notify-alert: desktop notification failed or no display available" >&2
    return 1
  fi
}

total_channels=0
failed_channels=0
for channel in $NOTIFY_CHANNELS; do
  total_channels=$((total_channels + 1))
  case "$channel" in
    ntfy)
      send_ntfy || failed_channels=$((failed_channels + 1))
      ;;
    email)
      send_email || failed_channels=$((failed_channels + 1))
      ;;
    desktop)
      send_desktop || failed_channels=$((failed_channels + 1))
      ;;
    *)
      echo "notify-alert: unknown channel '$channel'" >&2
      failed_channels=$((failed_channels + 1))
      ;;
  esac
done

if [[ "$total_channels" -eq 0 ]] || [[ "$failed_channels" -ge "$total_channels" ]]; then
  exit 1
fi
