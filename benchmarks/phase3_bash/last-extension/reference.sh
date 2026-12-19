while IFS= read -r line; do
  name=${line##*/}
  if [[ $name == *.* && $name != *. ]]; then
    prefix=${name%.*}
    if [[ -n $prefix ]]; then printf '%s\n' "${name##*.}"; else printf 'NONE\n'; fi
  else printf 'NONE\n'; fi
done
