# fish completion for hm-plan (dots Home Manager preview).
complete -c hm-plan -f
complete -c hm-plan -n '__fish_is_nth_token 1' -a 'ervin@lenovo ervinadrian@cloudtop ervin@hp ervin@aslan ervin@macbook-apple-silicon' -d 'Home Manager profile'
complete -c hm-plan -l flake -x -a '(__fish_complete_directories)' -d 'Flake checkout directory'
complete -c hm-plan -l content -d 'Print unified text diffs (may reveal secrets)'
complete -c hm-plan -l yes -d 'Skip the --content confirmation'
complete -c hm-plan -l impure -d 'Allow impure evaluation'
complete -c hm-plan -l show-trace -d 'Show evaluation traces'
