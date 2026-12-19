while IFS= read -r line; do
  name=${line##*/}
  if [[ $name == *.* && $name != *. ]]; then printf '%s\n' "${name##*.}"; else printf 'NONE\n'; fi
done
