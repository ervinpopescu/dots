# bash completion for the dots Home Manager / nix-darwin wrappers.
# Installed under each command name so bash-completion can lazy-load it.

_dots_hm_profiles="ervin@lenovo ervinadrian@cloudtop ervin@hp ervin@aslan ervin@macbook-apple-silicon"

_dots_reply() {
  mapfile -t COMPREPLY < <(compgen -W "$1" -- "${COMP_WORDS[COMP_CWORD]}")
}

_dots_hm_switch() {
  if ((COMP_CWORD == 1)); then
    _dots_reply "$_dots_hm_profiles"
  else
    _dots_reply "--rollback --impure --show-trace -v"
  fi
}

_dots_hm_preflight() {
  if ((COMP_CWORD == 1)); then
    _dots_reply "$_dots_hm_profiles"
  else
    _dots_reply "--content --yes --impure --show-trace"
  fi
}

_dots_hm_restore_backups() {
  if ((COMP_CWORD == 1)); then
    _dots_reply "--forward --rollback"
  else
    mapfile -t COMPREPLY < <(compgen -d -- "${COMP_WORDS[COMP_CWORD]}")
  fi
}

_dots_darwin_switch() {
  if [[ ${COMP_WORDS[COMP_CWORD - 1]} == --flake ]]; then
    _dots_reply ".#macbook-apple-silicon"
  else
    _dots_reply "--flake --rollback --impure --show-trace"
  fi
}

complete -F _dots_hm_switch hm-switch
complete -F _dots_hm_preflight hm-preflight
complete -F _dots_hm_restore_backups hm-restore-backups
complete -F _dots_darwin_switch darwin-switch
