emit() {
  printf '%s\n' "$2"
  if [[ $1 == 1 ]]; then return 11; fi
}
sink() {
  IFS= read -r row
  printf '%s\n' "$row"
  if [[ $1 == 1 ]]; then return 22; fi
}
tmp=$(mktemp) || exit 1
trap 'rm -f "$tmp"' EXIT
while IFS= read -r line; do
  if [[ $line != [01][01]:* ]]; then
    printf 'INVALID\n'
    continue
  fi
  emit "${line:0:1}" "${line#*:}" | sink "${line:1:1}" > "$tmp"
  rc=("${PIPESTATUS[@]}")
  if (( rc[0] || rc[1] )); then
    printf 'FAILED:%d:%d\n' "${rc[@]}"
  else
    printf 'SAVED:'
    cat "$tmp"
  fi
done
