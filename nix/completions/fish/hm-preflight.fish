# fish completion for hm-preflight (dots Home Manager preview).
complete -c hm-preflight -f
complete -c hm-preflight -n '__fish_is_nth_token 1' -a 'ervin@lenovo ervinadrian@cloudtop ervin@hp ervin@aslan ervin@macbook-apple-silicon' -d 'Home Manager profile'
complete -c hm-preflight -l content -d 'Print unified text diffs (may reveal secrets)'
complete -c hm-preflight -l yes -d 'Skip the --content confirmation'
complete -c hm-preflight -l impure -d 'Allow impure evaluation'
complete -c hm-preflight -l show-trace -d 'Show evaluation traces'
