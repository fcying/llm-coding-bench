while IFS= read -r line; do
  if [[ $line == OK ]]; then printf 'accepted\n'; else printf 'rejected\n'; fi
done
exit 0
