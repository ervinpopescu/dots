#!/bin/bash

# Ensure script is run as root
if [ "$EUID" -ne 0 ]; then
  echo "Please run as root (sudo)."
  exit 1
fi

# Get new IP for the domain
new_ip=$(dig -4 TXT +short o-o.myaddr.l.google.com @ns1.google.com | tr -d '"')

if [ -z "$new_ip" ]; then
  echo "Error: Could not fetch new IP."
  exit 1
fi

if [[ ! "$new_ip" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; then
  echo "Error: Invalid IPv4 address '$new_ip'." >&2
  exit 1
fi
IFS='.' read -r o1 o2 o3 o4 <<<"$new_ip"
for octet in "$o1" "$o2" "$o3" "$o4"; do
  if [ "$octet" -gt 255 ]; then
    echo "Error: Invalid IPv4 octet in '$new_ip'." >&2
    exit 1
  fi
done

echo "Updating /etc/hosts with new IP: $new_ip"

# Detect OS for sed syntax
if [[ "$OSTYPE" == "darwin"* ]]; then
  # macOS requires an extension argument for -i (empty string for no backup)
  sed -E -i '' "s/^[0-9.]+[[:space:]]+home$/$new_ip home/" /etc/hosts
else
  # GNU sed (Linux)
  sed -E -i "s/^[0-9.]+[[:space:]]+home$/$new_ip home/" /etc/hosts
fi
