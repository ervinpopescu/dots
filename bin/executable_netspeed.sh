#!/bin/bash

# Function to get bytes on Linux
get_bytes_linux() {
  local iface="$1"
  awk -v iface="$iface" '
    {
      idx = index($0, ":")
      if (idx > 0) {
        name = substr($0, 1, idx - 1)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", name)
        if (name == iface) {
          rest = substr($0, idx + 1)
          gsub(/^[[:space:]]+/, "", rest)
          split(rest, fields, /[[:space:]]+/)
          print fields[1], fields[9]
          exit
        }
      }
    }
  ' /proc/net/dev
}

# Function to get bytes on macOS
get_bytes_macos() {
  local iface="$1"
  netstat -ib | awk -v iface="$iface" '$1 == iface {print $7, $10; exit}'
}

os=$(uname -s)

if [ "$os" = "Linux" ]; then
  # Detect default interface
  interface=$(ip route | awk '/default/ {print $5}' | head -n1)
  if [ -z "$interface" ]; then interface="eth0"; fi

  read -r rx1 tx1 <<<"$(get_bytes_linux "$interface")"
  sleep 1
  read -r rx2 tx2 <<<"$(get_bytes_linux "$interface")"

elif [ "$os" = "Darwin" ]; then
  # Detect default interface on macOS
  interface=$(route get 8.8.8.8 | grep interface | awk '{print $2}')
  if [ -z "$interface" ]; then interface="en0"; fi

  read -r rx1 tx1 <<<"$(get_bytes_macos "$interface")"
  sleep 1
  read -r rx2 tx2 <<<"$(get_bytes_macos "$interface")"
else
  echo "Unsupported OS"
  exit 1
fi

# For finer precision (floating point), use awk
awk -v r1="$rx1" -v r2="$rx2" -v t1="$tx1" -v t2="$tx2" 'BEGIN {
    printf "↓%.2fMB/s ↑%.2fMB/s", (r2-r1)/1048576, (t2-t1)/1048576
}'
