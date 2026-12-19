while IFS= read -r line; do
  if [[ -z $line || $line == *[!0123456789]* ]]; then printf 'INVALID\n'; else printf '%s\n' "$line"; fi
done
