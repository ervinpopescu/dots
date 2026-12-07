# fish completion for hm-switch (dots Home Manager wrapper).
complete -c hm-switch -f
complete -c hm-switch -n '__fish_is_nth_token 1' -a 'ervin@lenovo ervinadrian@cloudtop ervin@hp ervin@aslan ervin@macbook-apple-silicon' -d 'Home Manager profile'
complete -c hm-switch -l rollback -d 'Roll back to the previous generation'
complete -c hm-switch -l impure -d 'Allow impure evaluation'
complete -c hm-switch -l show-trace -d 'Show evaluation traces'
complete -c hm-switch -s v -d 'Verbose output'
