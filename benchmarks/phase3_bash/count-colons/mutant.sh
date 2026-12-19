while IFS= read -r line; do
  if [[ $line == *:* ]]; then printf '1\n'; else printf '0\n'; fi
done
