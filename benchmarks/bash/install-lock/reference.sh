dir=$(mktemp -d) || exit 1
trap 'rm -rf -- "$dir"' EXIT
cd "$dir" || exit 1
install_one() (
  if [[ -e lock ]]; then
    printf 'BUSY\n'
    exit 0
  fi
  : > lock
  trap 'rm -f stage backup lock' EXIT
  printf '%s' "$2" > stage
  if [[ $1 == REJECT ]]; then
    printf 'FAILED\n'
    exit 0
  fi
  if [[ -e live ]]; then mv live backup; fi
  if [[ $1 == INTERRUPT ]]; then
    if [[ -e backup ]]; then mv backup live; fi
    printf 'FAILED\n'
    exit 0
  fi
  mv stage live
  printf 'OK\n'
)
while IFS= read -r line; do
  case $line in
    HOLD) : > lock ;;
    FREE) rm -f lock ;;
    SHOW)
      if [[ -e lock ]]; then printf 'BUSY '; else printf 'FREE '; fi
      if [[ -e stage || -e backup ]]; then printf 'DIRTY '; else printf 'CLEAN '; fi
      if [[ -e live ]]; then printf 'LIVE:%s\n' "$(cat live)"; else printf 'MISSING\n'; fi ;;
    *) install_one "${line%% *}" "${line#* }" ;;
  esac
done
