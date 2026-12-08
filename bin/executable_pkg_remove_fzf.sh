#!/bin/bash

list_pkgs() {
  if command -v expac >/dev/null 2>&1; then
    expac -H M '%-20n\t%10d' | sort -k2 -h
  else
    pacman -Qi | awk '/^Name/ { name=$3 } /^Installed Size/ { print name "\t" $4 $5 }'
  fi
}
export -f list_pkgs

list_pkgs |
  fzf \
    -m \
    --with-nth=1.. \
    --header 'Press CTRL-R to reload' \
    --preview 'pacman -Qil {1}' \
    --layout=reverse \
    --bind 'ctrl-r:reload(bash -c list_pkgs)' \
    --bind 'enter:execute(sudo pacman -Rns {+1})+clear-query+reload(bash -c list_pkgs)' \
    --bind end:last \
    --bind home:first
