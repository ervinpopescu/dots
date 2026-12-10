# fish completion for hm-apply (dots Home Manager wrapper).
complete -c hm-apply -f
complete -c hm-apply -n '__fish_is_nth_token 1' -a 'ervin@lenovo ervinadrian@cloudtop ervin@hp ervin@aslan ervin@macbook-apple-silicon' -d 'Home Manager profile'
complete -c hm-apply -l flake -x -a '(__fish_complete_directories)' -d 'Flake checkout directory'
complete -c hm-apply -l rollback -d 'Roll back to the previous generation'
complete -c hm-apply -l impure -d 'Allow impure evaluation'
complete -c hm-apply -l show-trace -d 'Show evaluation traces'
complete -c hm-apply -s v -d 'Verbose output'
