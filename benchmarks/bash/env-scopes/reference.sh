export LC_ALL=C
for key in "${!APP_@}"; do unset "$key"; done
export APP_MODE=prod APP_NOTE=

scope() (
  local line key value
  while IFS= read -r line; do
    if [[ $line == BEGIN ]]; then
      scope child
    elif [[ $line == END ]]; then
      if [[ $1 == child ]]; then return 0; fi
      printf 'INVALID\n'
    elif [[ $line =~ ^SET\ (APP_[A-Z]{1,8})=(.*)$ ]]; then
      key=${BASH_REMATCH[1]}
      value=${BASH_REMATCH[2]}
      export "$key=$value"
    elif [[ $line =~ ^(UNSET|GET)\ (APP_[A-Z]{1,8})$ ]]; then
      key=${BASH_REMATCH[2]}
      if [[ ${BASH_REMATCH[1]} == UNSET ]]; then
        unset "$key"
      elif [[ -v $key ]]; then
        printf 'SET:%s\n' "${!key}"
      else
        printf 'UNSET\n'
      fi
    else
      printf 'INVALID\n'
    fi
  done
)
scope root
