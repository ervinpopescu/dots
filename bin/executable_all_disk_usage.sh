#!/bin/bash

if command -v df >/dev/null; then
  df -k | awk 'NR>1 {used+=$3; total+=$2} END {printf "%.2fG / %.2fG", used/1048576, total/1048576}'
else
  echo "Error: df command not found"
  exit 1
fi
