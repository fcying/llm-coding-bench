while IFS= read -r line; do
  rest=${line//[^:]/}
  printf '%s\n' "${#rest}"
done
