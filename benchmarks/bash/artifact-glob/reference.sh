export LC_ALL=C
root=$(mktemp -d) || exit 1
trap 'rm -rf -- "$root"' EXIT
dir=$root/build
mkdir "$dir"
: > "$root/target"
shopt -s nullglob
IFS=
while read -r -d '' record; do
  value=${record:2}
  path=$dir/$value
  if [[ -z $value || $value == */* ]]; then
    printf 'ERROR\0'
  elif [[ $record == Q* ]]; then
    if [[ $value == *'['* || $value == *'\'* ]]; then
      printf 'ERROR\0'
      continue
    fi
    count=0
    for file in "$dir"/$value; do
      [[ -f $file && ! -L $file ]] || continue
      printf 'FILE %s\0' "${file##*/}"
      ((++count))
    done
    printf 'END %d\0' "$count"
  elif [[ -e $path || -L $path ]]; then
    printf 'ERROR\0'
  else
    case $record in
      F*) : > "$path" ;;
      D*) mkdir -- "$path" ;;
      L*) ln -s -- "$root/target" "$path" ;;
    esac
  fi
done
