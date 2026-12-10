# fish completion for darwin-apply (dots nix-darwin wrapper).
complete -c darwin-apply -f
complete -c darwin-apply -l flake -x -a '.#macbook-apple-silicon' -d 'Flake reference'
complete -c darwin-apply -l rollback -d 'Roll back to the previous generation'
complete -c darwin-apply -s G -l switch-generation -x -d 'Switch to a specific generation'
complete -c darwin-apply -l impure -d 'Allow impure evaluation'
complete -c darwin-apply -l show-trace -d 'Show evaluation traces'
