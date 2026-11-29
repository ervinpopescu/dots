#!/bin/bash

script_dir="$(cd "$(dirname "$0")" && pwd)"

# Kill any existing wallpaper.sh instances
pkill -f "wallpaper.sh" || true

# Start new instance
"$script_dir/wallpaper.sh" "$@" &
