# bookmarks
while IFS=' ' read -r x y; do
    [[ -z "$x" || "$x" == \#* ]] && continue
    alias "$x"="$HOME/$y"
    export "$x"="$HOME/$y"
done < "$ZDOTDIR/files/bookmarks"
