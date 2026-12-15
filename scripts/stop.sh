#!/usr/bin/env bash
# stop.sh — stop native control-plane processes started by start.sh
#
# Usage:
#   ./stop.sh           # stop everything (control-plane processes + zenoh)
#   ./stop.sh native    # stop every PID-managed process; leave Docker infrastructure
#   ./stop.sh zenoh     # stop zenoh router only
#   ./stop.sh <name>    # stop one named service (admin-control, cert-renewer,
#                       #   presence, supervisor)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"   # -P: the real folder, also when called through a symlink
COMPOSE_DIR="$SCRIPT_DIR/compose"
ENV_FILE="$SCRIPT_DIR/compose/.env"
MODE="${1:-all}"

# ── Load .env (safe — no shell re-parsing of values, same as start.sh) ────
if [[ -f "$ENV_FILE" ]]; then
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%%$'\r'}"
        [[ -z "$line" || "$line" == \#* ]] && continue
        [[ "$line" != *=* ]] && continue
        key="${line%%=*}"
        val="${line#*=}"
        [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
        printf -v "$key" '%s' "$val"
        # shellcheck disable=SC2163  # $key holds a variable NAME (set above via printf -v),
        # not the value to export — exporting by that name is the intended idiom here.
        export "$key"
    done < "$ENV_FILE"
fi

# Must match start.sh/run.sh's in-repo default.
POD_STATE_DIR="${POD_STATE_DIR:-$SCRIPT_DIR/compose/state}"
PID_DIR="$POD_STATE_DIR/.pids"
# shellcheck source=scripts/_zenoh.sh
. "$SCRIPT_DIR/scripts/_zenoh.sh"

# Canonical form of an absolute path (symlinks resolved, the file need not exist); anything else unchanged. Process paths are
# compared in this form: a service started before the install folder moved keeps the old path in its command line, and the old
# path is a symlink to the new one (gateway4, 2026-12-10: /home/gateway4/efdi-router -> /gateway). An exact string match took
# such a process for a stranger, so start.sh launched a second copy of every service and stop.sh could not stop the first.
_canon() {
    if [[ "$1" == /* ]]; then realpath -m -- "$1"; else printf '%s\n' "$1"; fi
}

is_bridge_pid() {
    local pid="$1" arg compose script_dir
    [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null && [[ -r "/proc/$pid/cmdline" ]] || return 1
    compose=$(_canon "$COMPOSE_DIR"); script_dir=$(_canon "$SCRIPT_DIR")
    while IFS= read -r -d '' arg; do
        arg=$(_canon "$arg")
        # transformer/: routes run compose/../transformer/main.py, outside compose/ once resolved
        [[ "$arg" == "$compose/"* || "$arg" == "$script_dir/scripts/"* || "$arg" == "$script_dir/transformer/"* ]] && return 0
    done < "/proc/$pid/cmdline"
    return 1
}

stop_scripts() {
    local pattern="${1:-*}"
    if [[ ! -d "$PID_DIR" ]]; then return; fi
    for pid_file in "$PID_DIR"/$pattern.pid; do
        [[ -f "$pid_file" ]] || continue
        name="$(basename "$pid_file" .pid)"
        pid="$(cat "$pid_file")"
        if is_bridge_pid "$pid"; then
            kill "$pid" 2>/dev/null && echo "  [stop] $name (pid $pid)"
        else
            echo "  [gone] $name PID file is stale or belongs to another process"
        fi
        rm -f "$pid_file"
    done
}

stop_zenoh() {
    echo "  [stop] zenoh-router ($(zenoh_mode))"
    zenoh_down
}

case "$MODE" in
    all)
        echo "=== Stopping all ==="
        stop_scripts "*"
        stop_zenoh
        ;;
    native)
        echo "=== Stopping native control-plane processes ==="
        stop_scripts "*"
        ;;
    zenoh)
        stop_zenoh
        ;;
    edge-translate)
        echo "=== Stopping $MODE ==="
        stop_scripts "edge-translate-*"
        echo "Done."
        exit 0
        ;;
    admin-control|cert-renewer|presence|supervisor|router-watchdog|edge-udp-ingress|edge-control)
        echo "=== Stopping $MODE ==="
        stop_scripts "$MODE"
        echo "Done."
        exit 0
        ;;
    *)
        echo "Usage: $0 [all|native|zenoh|admin-control|cert-renewer|presence|supervisor|router-watchdog|edge-udp-ingress|edge-control|edge-translate]"
        exit 1
        ;;
esac

echo "Done."
