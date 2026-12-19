#!/usr/bin/env bash
while IFS= read -r line; do
    if [[ ${line^^} == GO ]]; then
        printf 'RUN\n'
    else
        printf 'WAIT\n'
    fi
done
