#!/bin/bash

if command -v df >/dev/null; then
  output=$(df -h "$HOME" | awk 'NR==2 {print $5, $3 "/" $2}')
  usage_percent=$(echo "$output" | awk '{print $1}')
  usage_ratio=$(echo "$output" | awk '{print $2}')

  echo "$usage_ratio (${usage_percent%\%})"
else
  echo "df command not found"
  exit 1
fi
