#!/bin/bash
# shellcheck disable=SC2154
# @arg directory! Directory to search hardlinks in
# @arg target-directory+ <DIR> Target directory

get_inode() {
  if command -v eza >/dev/null 2>&1; then
    eza -i -d "$1" | awk '{print $1}'
  else
    ls -di "$1" | awk '{print $1}'
  fi
}

eval "$(argc --argc-eval "$0" "$@")"
while IFS= read -r -d '' file; do
  inode=$(get_inode "$file")
  if [ -n "$inode" ]; then
    printf '\033[0mFor the file \033[0;33m%s\033[0m we have inode \033[0;33m%s\033[0m and the following hardlinks:\n' "$file" "$inode"
    find "$argc_directory" -inum "$inode" 2>/dev/null
    printf "\n"
  fi
done < <(find "$argc_target_directory" -type f -print0 | sort -z)
