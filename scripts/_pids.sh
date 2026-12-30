#!/usr/bin/env bash
# Is a process number still one of this install's services? Used by start.sh and stop.sh, which set SCRIPT_DIR and COMPOSE_DIR.

# Canonical form of an absolute path (symlinks resolved, the file need not exist); anything else unchanged. Process paths are
# compared in this form: a service started before the install folder moved keeps the old path in its command line, and the old
# path is a symlink to the new one. An exact string match took
# such a process for a stranger, so start.sh launched a second copy of every service and stop.sh could not stop the first.
_canon() {
    if [[ "$1" == /* ]]; then realpath -m -- "$1"; else printf '%s\n' "$1"; fi
}

is_bridge_pid() {  # is_bridge_pid <pid> [script, relative to compose/ or to the install folder]
    local pid="$1" expected_script="${2:-}" arg compose script_dir want_compose="" want_root="" efdi_process=1
    [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null && [[ -r "/proc/$pid/cmdline" ]] || return 1
    compose=$(_canon "$COMPOSE_DIR")
    # shellcheck disable=SC2153  # not script_dir: the caller's SCRIPT_DIR
    script_dir=$(_canon "$SCRIPT_DIR")
    # The expected path goes through the same _canon: a transformer route runs compose/../transformer/main.py, which is outside
    # compose/ once resolved (and the venv python3 resolves to /usr/bin), so both compose/ and transformer/ count as ours.
    [[ -n "$expected_script" ]] && { want_compose=$(_canon "$COMPOSE_DIR/$expected_script"); want_root=$(_canon "$SCRIPT_DIR/$expected_script"); }
    while IFS= read -r -d '' arg; do
        arg=$(_canon "$arg")
        [[ -n "$expected_script" && ( "$arg" == "$want_compose" || "$arg" == "$want_root" ) ]] && return 0
        [[ "$arg" == "$compose/"* || "$arg" == "$script_dir/transformer/"* ]] && efdi_process=0
    done < "/proc/$pid/cmdline"
    # A service's implementation may change during an upgrade (for example, a
    # service's script moving between layers/ and bridges/). Treat
    # the PID-file's still-live EFDI process as running until an explicit stop
    # or restart removes it; otherwise a normal launcher run can duplicate the
    # same Zenoh subscriber.
    return "$efdi_process"
}
