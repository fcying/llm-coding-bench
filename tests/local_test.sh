#!/usr/bin/env bash
set +x
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." || exit 1

usage() {
    echo 'Usage: tests/local_test.sh [MODEL [REASONING]]'
    echo 'No arguments: run the queue below. Omit REASONING to use the model default in ~/bin/bench_env.sh.'
}

# Copy the block between the markers to ~/bin/bench_env.sh and edit it there.
# Usage: source ~/bin/bench_env.sh MODEL [REASONING]
: <<'BENCH_ENV_SH'
bench_model="${1:-}"
bench_reasoning="${2:-}"

case "$bench_model" in
    terra|luna)
        export BENCH_MODEL="gpt-6-$bench_model"
        export BENCH_LABEL=""
        export BENCH_BASE_URL="http://10.0.0.1:8080/v1"
        export BENCH_API_KEY="${ONLINE_API_KEY:-}"
        if [[ $bench_model == luna ]]; then
            export BENCH_REASONING="${bench_reasoning:-max}"
        else
            export BENCH_REASONING="${bench_reasoning:-high}"
        fi
        ;;
    qwen)
        export BENCH_MODEL="Qwen4-35B-A3B"
        export BENCH_LABEL="Heretic-v3"
        export BENCH_BASE_URL="http://10.0.0.1:8081/v1"
        export BENCH_API_KEY="${LOCAL_API_KEY:-}"
        export BENCH_REASONING="${bench_reasoning:-high}"
        ;;
    *)
        printf 'Unknown profile: %s\n' "$bench_model" >&2
        return 1
        ;;
esac

printf 'MODEL=%s LABEL=%s REASONING=%s\n' "$BENCH_MODEL" "$BENCH_LABEL" "$BENCH_REASONING"
BENCH_ENV_SH

run_one() (
    unset BENCH_MODEL BENCH_API_KEY BENCH_BASE_URL BENCH_REASONING BENCH_LABEL
    source "$HOME/bin/bench_env.sh" "$1" "$2" || exit 1
    python3 run.py
)

models=()
levels=()
bench() {
    models+=("$1")
    levels+=("${2:-}")
}

run_bench() {
    ((runs += 1))
    printf '[%d] %s (%s)\n' "$runs" "$1" "${2:-model default}"
    run_one "$1" "${2:-}"
    local status=$?
    case $status in
        0) ;;
        130|143) exit "$status" ;;
        *)
            printf '[%d] %s (%s) failed (exit %d)\n' "$runs" "$1" "${2:-model default}" "$status" >&2
            ((failed += 1))
            ;;
    esac
}

if [[ $1 == --help || $1 == -h ]]; then
    usage
    exit 0
fi
if (( $# > 2 )) || [[ $# != 0 && ( -z $1 || $1 == -* ) ]]; then
    usage >&2
    exit 2
fi
if [[ ! -r $HOME/bin/bench_env.sh ]]; then
    echo 'Cannot read ~/bin/bench_env.sh' >&2
    exit 1
fi

trap 'exit 130' INT
runs=0
failed=0
if (( $# )); then
    bench "$@"
else
    # Default queue: one model and reasoning level per line.
    bench terra high
    bench luna max
    # bench luna high
    # bench qwen high

    printf 'Batch queue (%d runs):\n' "${#models[@]}"
    for i in "${!models[@]}"; do
        printf '  [%d] %s (%s)\n' "$((i + 1))" "${models[i]}" "${levels[i]:-model default}"
    done
fi
for i in "${!models[@]}"; do
    run_bench "${models[i]}" "${levels[i]}"
done
printf '\nRuns: %d, failed: %d\n' "$runs" "$failed"
(( failed == 0 ))
