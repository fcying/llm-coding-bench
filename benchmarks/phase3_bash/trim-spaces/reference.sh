while IFS= read -r line; do
  line=${line#"${line%%[! ]*}"}
  line=${line%"${line##*[! ]}"}
  printf '%s\n' "$line"
done
