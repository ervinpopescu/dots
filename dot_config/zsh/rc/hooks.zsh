autoload -Uz add-zsh-hook

precmd_reset_terminal() {
    printf '%b' '\e[0m\e(B\e)0\017\e[?5l\e7\e[0;0r\e8'
}
add-zsh-hook -Uz precmd precmd_reset_terminal

chpwd_list() {
  lla
}
add-zsh-hook chpwd chpwd_list

if [[ -r "${ZDOTDIR:-$XDG_CONFIG_HOME/zsh}/nix/hooks-init.zsh" ]]; then
  source "${ZDOTDIR:-$XDG_CONFIG_HOME/zsh}/nix/hooks-init.zsh"
else
  command -v direnv >/dev/null && eval "$(direnv hook zsh)"
  command -v zoxide >/dev/null && eval "$(zoxide init zsh)"
fi
