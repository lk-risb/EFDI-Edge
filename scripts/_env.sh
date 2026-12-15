#!/usr/bin/env bash
# Load a KEY=VALUE settings file WITHOUT letting the shell run what is in a value (`$(...)`, a backtick, `;`): the console writes compose/.env, so a
# value is data, never a command (same rule as the loader in start.sh; goat changelog 2026-11-13 fixed the same class). One pair of surrounding
# quotes is removed so a hand-edited `KEY="a b"` still works. Usage: efdi_load_env <file>   (variables are exported)
efdi_load_env() {
    local file="$1" line key val
    [[ -f "$file" ]] || return 0
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%%$'\r'}"
        [[ -z "$line" || "$line" == \#* || "$line" != *=* ]] && continue
        key="${line%%=*}"; val="${line#*=}"
        [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
        if [[ "$val" =~ ^\"(.*)\"$ || "$val" =~ ^\'(.*)\'$ ]]; then val="${BASH_REMATCH[1]}"; fi
        printf -v "$key" '%s' "$val"
        export "${key?}"
    done < "$file"
}
