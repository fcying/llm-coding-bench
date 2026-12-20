work() { printf '%s\n' "$1"; return "$2"; }
queue=()
n=0
while IFS= read -r line; do
  ((++n))
  read -r 'dev[n]' 'first[n]' 'second[n]' rest <<< "$line"
  label[n]=${line#* * * }
  attempt[n]=1
  queue+=("$n")
done
dir=$(mktemp -d) || exit 1
trap 'rm -rf -- "$dir"' EXIT
stop=0
while (( ${#queue[@]} && !stop )); do
  head=${queue[0]}
  wave=("$head")
  pending=()
  for i in "${queue[@]:1}"; do
    if (( ${#wave[@]} == 1 )) && [[ ${dev[i]} != "${dev[head]}" ]]; then
      wave+=("$i")
    else
      pending+=("$i")
    fi
  done
  queue=("${pending[@]}")
  for i in "${wave[@]}"; do
    code=${first[i]}
    if (( attempt[i] == 2 )); then code=${second[i]}; fi
    work "${label[i]}" "$code" > "$dir/$i" &
    pid[i]=$!
  done
  for i in "${wave[@]}"; do
    code=0
    wait "${pid[i]}" || code=$?
    printf 'RUN %d.%d=%d:' "$i" "${attempt[i]}" "$code"
    cat "$dir/$i"
    if (( code == 75 && attempt[i] == 1 )); then
      queue+=("$i")
      attempt[i]=2
    fi
    if (( code == 125 )); then stop=1; fi
  done
done
for i in "${queue[@]}"; do
  printf 'SKIP %d.%d\n' "$i" "${attempt[i]}"
done
