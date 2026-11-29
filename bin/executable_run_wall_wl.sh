#!/bin/bash

script_dir="$(cd "$(dirname "$0")" && pwd)"

mapfile -t pids < <(pgrep wallpaper-wl.sh | sort -r)
n_pids=${#pids[@]}
for i in $(seq 0 $((n_pids - 1))); do
  kill -9 "${pids[$i]}"
done

"$script_dir/wallpaper-wl.sh" "$@" &
