export LC_ALL=C
args=()
bytes=8
index=0
flush() {
  if (( ${#args[@]} )); then
    printf 'RUN %d %d\0' "${#args[@]}" "$bytes"
    printf '%s\0' send -- "${args[@]}"
    args=()
    bytes=8
  fi
}
while IFS= read -r -d '' arg; do
  ((++index))
  cost=$(( ${#arg} + 1 ))
  if (( ${#args[@]} == 3 || bytes + cost > 20 )); then flush; fi
  if (( bytes + cost > 20 )); then
    printf 'OVERSIZE %d\0' "$index"
    continue
  fi
  args+=("$arg")
  ((bytes += cost))
done
flush
if [[ -n $arg ]]; then printf 'TRUNCATED %d\0' "$((index+1))"; fi
