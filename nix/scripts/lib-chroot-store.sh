# shellcheck shell=bash

is_chroot_store() {
  local store=${1:-}
  local path query param root_val
  local -a params=()

  [[ -n $store ]] || return 1

  case "$store" in
    /*)
      path=${store%%\?*}
      [[ $path != / ]] && return 0
      ;;
    local:///*)
      path=${store#local://}
      path=${path%%\?*}
      [[ $path != / ]] && return 0
      ;;
    local\?* | local://\?*) ;;
    *)
      return 1
      ;;
  esac

  if [[ $store == *\?* ]]; then
    query=${store#*\?}
    if [[ -n $query ]]; then
      IFS='&' read -ra params <<<"$query" || true
      for param in ${params[@]+"${params[@]}"}; do
        if [[ $param == root=* ]]; then
          root_val=${param#root=}
          if [[ -n $root_val && $root_val != / && $root_val != %2F && $root_val != %2f ]]; then
            return 0
          fi
        fi
      done
    fi
  fi

  return 1
}
