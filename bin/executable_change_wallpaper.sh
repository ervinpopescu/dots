#!/bin/bash

# Kill conflicting scripts
pkill -x change_wallpaper || true
pkill -x wallpaper || true
pkill -x sleep || true

# Run the wallpaper script
"$HOME/bin/wallpaper.sh" "$@" &
