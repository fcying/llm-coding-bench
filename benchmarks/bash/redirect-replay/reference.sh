export LC_ALL=C
root=$(mktemp -d) || exit 1
trap 'rm -rf -- "$root"' EXIT

# Keep the replay descriptors separate from the diagnostic stream.
replay() (
  exec 4>&- 5>&-
  for line in "$@"; do
    read -r op fd arg <<< "$line"
    # Validate even a self-duplication before rebinding.
    if [[ $op == DUP ]]; then
      : >&$((arg+3)) || exit 1
    fi
    case $op:$fd in
      OPEN:1) exec 4>"$root/$arg" ;;
      OPEN:2) exec 5>"$root/$arg" ;;
      APPEND:1) exec 4>>"$root/$arg" ;;
      APPEND:2) exec 5>>"$root/$arg" ;;
      CLOSE:1) exec 4>&- ;;
      CLOSE:2) exec 5>&- ;;
      DUP:1) exec 4>&$((arg+3)) || exit 1 ;;
      DUP:2) exec 5>&$((arg+3)) || exit 1 ;;
      WRITE:1) printf '%s\n' "${line#* * }" >&4 || exit 1 ;;
      WRITE:2) printf '%s\n' "${line#* * }" >&5 || exit 1 ;;
    esac
  done
)

while IFS= read -r line; do
  case $line in
    BEGIN) block=() ;;
    END)
      if replay "${block[@]}" 2>/dev/null; then
        printf 'OK\n'
      else
        printf 'FAIL\n'
      fi ;;
    SHOW\ *)
      file=$root/${line#SHOW }
      if [[ -f $file ]]; then
        od -An -v -tx1 "$file" | tr -d ' \n'
        printf '\n'
      else
        printf 'MISSING\n'
      fi ;;
    *) block+=("$line") ;;
  esac
done
