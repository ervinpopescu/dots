# fish completion for darwin-switch (dots nix-darwin wrapper).
complete -c darwin-switch -f
complete -c darwin-switch -l flake -x -a '.#macbook-apple-silicon' -d 'Flake reference'
complete -c darwin-switch -l rollback -d 'Roll back to the previous generation'
complete -c darwin-switch -l impure -d 'Allow impure evaluation'
complete -c darwin-switch -l show-trace -d 'Show evaluation traces'
