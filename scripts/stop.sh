#!/usr/bin/env bash
# stop.sh — stop native control-plane processes started by start.sh
#
# Usage:
#   ./stop.sh           # stop everything (control-plane processes + zenoh)
#   ./stop.sh native    # stop every PID-managed process; leave Docker infrastructure
#   ./stop.sh zenoh     # stop zenoh router only
#   ./stop.sh <name>    # stop one named service (cert-renewer,
#                       #   presence, supervisor)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"   # -P: the real folder, also when called through a symlink
COMPOSE_DIR="$SCRIPT_DIR/compose"
ENV_FILE="$SCRIPT_DIR/compose/.env"
MODE="${1:-all}"

# shellcheck source=scripts/_env.sh
. "$SCRIPT_DIR/scripts/_env.sh"
# shellcheck source=scripts/_pids.sh
. "$SCRIPT_DIR/scripts/_pids.sh"
efdi_load_env "$ENV_FILE"

# Must match start.sh's in-repo default.
POD_STATE_DIR="${POD_STATE_DIR:-$SCRIPT_DIR/compose/state}"
PID_DIR="$POD_STATE_DIR/.pids"
# shellcheck source=scripts/_zenoh.sh
. "$SCRIPT_DIR/scripts/_zenoh.sh"

stop_scripts() {
    local pattern="${1:-*}"
    if [[ ! -d "$PID_DIR" ]]; then return; fi
    for pid_file in "$PID_DIR"/$pattern.pid; do
        [[ -f "$pid_file" ]] || continue
        name="$(basename "$pid_file" .pid)"
        pid="$(cat "$pid_file")"
        if is_bridge_pid "$pid" scripts/pki/renew-step-identities.sh; then      # or any program of compose/ and transformer/: this service alone is a script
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
    cert-renewer|presence|supervisor|router-watchdog|edge-udp-ingress|edge-control)
        echo "=== Stopping $MODE ==="
        stop_scripts "$MODE"
        echo "Done."
        exit 0
        ;;
    *)
        echo "Usage: $0 [all|native|zenoh|cert-renewer|presence|supervisor|router-watchdog|edge-udp-ingress|edge-control|edge-translate]"
        exit 1
        ;;
esac

echo "Done."
