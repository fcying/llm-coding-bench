while IFS= read -r line; do
  if [[ -z $line || $line == *[!0123456789]* ]]; then
    printf 'INVALID\n'
  else
    value=${line#"${line%%[!0]*}"}
    printf '%s\n' "${value:-0}"
  fi
done
