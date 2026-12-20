options=1
while IFS= read -r arg; do
  if (( options )); then
    case $arg in
      --) options=0; continue ;;
      -?*) printf 'OPT:%s\n' "$arg"; continue ;;
    esac
    options=0
  fi
  printf 'ARG:%s\n' "$arg"
done
