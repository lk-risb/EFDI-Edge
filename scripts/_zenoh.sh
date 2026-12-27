# shellcheck shell=bash
# The Zenoh router can run as a Docker container (default on a Debian host) or as the plain zenohd binary
# (EFDI_ZENOH_MODE=native, chosen automatically when there is no docker command but the binary is there: the Debian "pod"
# container used on a Teltonika router; a machine with neither gets Docker from install.sh). Every script that starts, stops or checks the router goes through these functions.
# Needs POD_STATE_DIR; the docker functions also need COMPOSE_FILE and ENV_FILE.

ZENOH_BIN="${EFDI_ZENOHD:-/opt/zenoh/zenohd}"

zenoh_mode() {
    case "${EFDI_ZENOH_MODE:-}" in docker|native) echo "$EFDI_ZENOH_MODE"; return ;; esac
    if command -v docker >/dev/null 2>&1 || [ ! -x "$ZENOH_BIN" ]; then echo docker; else echo native; fi
}

_zenoh_pid_file() { echo "${POD_STATE_DIR:?POD_STATE_DIR not set}/.pids/zenoh.pid"; }

zenoh_native_running() {
    local pid
    pid="$(cat "$(_zenoh_pid_file)" 2>/dev/null)" || return 1
    [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null \
        && tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q zenohd
}

# True when the router answers on the loopback port the control plane uses (what the Docker healthcheck probes).
zenoh_listening() {
    (exec 3<>"/dev/tcp/127.0.0.1/${ZENOH_LOCAL_TCP_PORT:-7448}") 2>/dev/null && { exec 3>&-; return 0; }
    return 1
}

zenoh_native_up() {
    [[ -x "$ZENOH_BIN" ]] || { echo "zenohd not found at $ZENOH_BIN (set EFDI_ZENOHD)" >&2; return 1; }
    local config="${POD_STATE_DIR}/zenoh/config.json5"
    [[ -f "$config" ]] || { echo "Zenoh config missing: $config (run install.sh)" >&2; return 1; }
    if zenoh_native_running; then echo "  zenohd already running"; return 0; fi
    mkdir -p "${POD_STATE_DIR}/.pids" "${POD_STATE_DIR}/logs"
    ( exec setsid "$ZENOH_BIN" -c "$config" >> "${POD_STATE_DIR}/logs/zenoh.log" 2>&1 ) &
    echo $! > "$(_zenoh_pid_file)"
    local waited=0
    while (( waited < 40 )); do
        zenoh_listening && return 0
        sleep 0.5; waited=$((waited + 1))
    done
    echo "zenohd did not open 127.0.0.1:${ZENOH_LOCAL_TCP_PORT:-7448} — see ${POD_STATE_DIR}/logs/zenoh.log" >&2
    return 1
}

zenoh_native_down() {
    local pid waited=0 p
    pid="$(cat "$(_zenoh_pid_file)" 2>/dev/null)" || pid=""
    # A stale or missing pid file must not leave an orphaned zenohd holding port 7447: find it by its command line instead.
    if ! { [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null && tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q zenohd; }; then
        pid=""
        for p in /proc/[0-9]*; do
            tr '\0' ' ' < "$p/cmdline" 2>/dev/null | grep -q '^[^ ]*zenohd ' && { pid="${p#/proc/}"; break; }
        done
    fi
    if [[ -n "$pid" ]]; then
        kill "$pid" 2>/dev/null
        # zenohd closes its links before it exits and keeps the listening port until then: a restart that starts the new one too
        # early fails with "Address already in use". Wait for the old process (10 s), then force it.
        while kill -0 "$pid" 2>/dev/null && (( waited < 20 )); do sleep 0.5; waited=$((waited + 1)); done
        kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null
    fi
    rm -f "$(_zenoh_pid_file)"
    return 0
}

zenoh_up() {        # start the router if it is not running
    if [[ "$(zenoh_mode)" == native ]]; then zenoh_native_up
    else docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" up -d zenoh-router; fi
}

zenoh_down() {
    if [[ "$(zenoh_mode)" == native ]]; then zenoh_native_down
    else docker compose -f "$COMPOSE_FILE" stop zenoh-router 2>/dev/null || true; fi
}

zenoh_restart() {
    if [[ "$(zenoh_mode)" == native ]]; then zenoh_native_down; sleep 1; zenoh_native_up
    else docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" restart zenoh-router; fi
}

zenoh_is_up() {
    if [[ "$(zenoh_mode)" == native ]]; then zenoh_native_running && zenoh_listening
    else docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" ps zenoh-router --format "{{.Status}}" 2>/dev/null | grep -q "healthy\|Up"; fi
}

zenoh_logs() {
    if [[ "$(zenoh_mode)" == native ]]; then tail -n 50 "${POD_STATE_DIR}/logs/zenoh.log" 2>/dev/null || true
    else docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" logs --no-color --tail=50 zenoh-router 2>&1 || true; fi
}
