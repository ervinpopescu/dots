# fish completion for hm-restore-backups (dots collision backup restore).
complete -c hm-restore-backups -n '__fish_is_nth_token 1' -f -a '--forward --rollback' -d 'Restore mode'
