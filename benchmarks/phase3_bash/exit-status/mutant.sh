while IFS= read -r line; do
  [[ $line == OK ]] && echo accepted || echo rejected
  [[ $line == OK ]] || exit 1
done
