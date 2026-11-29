#!/bin/bash

base_folder="$(xdg-user-dir PICTURES)/wallpapers"
if [ -d "$base_folder/rand" ]; then
  folder="$base_folder/rand"
else
  folder="$base_folder"
fi
XDG_DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
wallpaper_folder_data="$XDG_DATA_HOME/wallpaper"
cache_until_now="$wallpaper_folder_data/tillnow"
mkdir -p "$wallpaper_folder_data"
touch "$cache_until_now"
# primary_display_wallpaper="$wallpaper_folder_data/output.png"

set_wall_and_lockscreen() {
  pkill swaybg
  if [[ "$2" == "all" ]]; then
    swaybg -o '*' -m fill -i "$1" &
  elif [[ "$2" != "" ]]; then
    swaybg -o "$2" -m fill -i "$1" &
  else
    echo "No displays specified" && exit 1
  fi
  ln -sf "$1" "$wallpaper_folder_data/lockscreen"
  notify-send -t 2000 "Wallpaper and lockscreen are set!"
}

case "$1" in
  "rand")
    while true; do
      mapfile -t all_walls < <(find "$folder" -maxdepth 1 \( ! -name .gitattributes \) -type f | sort)
      if [ ${#all_walls[@]} -eq 0 ]; then
        sleep 7200
        continue
      fi
      mapfile -t unseen < <(grep -vxFf "$cache_until_now" <(printf '%s\n' "${all_walls[@]}") || true)
      if [ ${#unseen[@]} -eq 0 ]; then
        truncate -s 0 "$cache_until_now"
        unseen=("${all_walls[@]}")
      fi
      wallpaper="$(printf '%s\n' "${unseen[@]}" | shuf -n 1)"
      printf '%s\n' "$wallpaper" >>"$cache_until_now"
      set_wall_and_lockscreen "$wallpaper" "$2"
      sleep 7200
    done
    ;;
  *)
    wallpaper="$1"
    {
      set_wall_and_lockscreen "$wallpaper" "$2"
      sleep 2
    } &>"$wallpaper_folder_data/log"
    ;;
esac
