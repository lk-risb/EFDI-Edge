#!/usr/bin/env bash
# start.sh — interactive EFDI-Edge service launcher
# Usage: ./start.sh [--restore]

# Intended patterns: colour escapes live in variables that are part of the printf format (SC2059), and A && B || C is used as a short if (SC2015).
# shellcheck disable=SC2059,SC2015

# ── OS facts first, in the RutOS login-banner layout ─────────────────────
# shellcheck source=/dev/null
. "$(dirname "${BASH_SOURCE[0]}")/_deps.sh"
_b="$(dirname "${BASH_SOURCE[0]}")/_banner.sh"
# shellcheck source=/dev/null
[[ -f "$_b" ]] && { . "$_b"; os_banner; }


SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"   # -P: the real folder, also when called through a symlink
COMPOSE_DIR="$SCRIPT_DIR/compose"
ENV_FILE="$SCRIPT_DIR/compose/.env"
VENV="$COMPOSE_DIR/venv"

# ── Load .env (safe — no shell re-parsing of values) ──────────────────────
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

if [[ -z "${EFDI_CONTROL_TOKEN:-}" && -n "${ZENOH_ADMIN_SECRET_KEY:-}" ]]; then
    EFDI_CONTROL_TOKEN="$(printf 'efdi-control-v1:%s' "$ZENOH_ADMIN_SECRET_KEY" | sha256sum | awk '{print $1}')"
    export EFDI_CONTROL_TOKEN
fi

export ZENOH_LOCAL_ENDPOINT="${ZENOH_LOCAL_ENDPOINT:-tcp/127.0.0.1:7448}"
# Exported (not just used to derive EFDI_CERT_DIR) so native Python bridges and
# the containerized admin can share the same certificate location. Defaults
# inside the repo, under compose/certs/ — gitignored, admins drop the router's
# certificates here rather than scattering them somewhere in $HOME.
export BUNDLE_DIR="${BUNDLE_DIR:-$SCRIPT_DIR/compose/certs}"
export EFDI_CERT_DIR="${EFDI_CERT_DIR:-$BUNDLE_DIR/efdi}"

# Runtime state (logs, PID files, Zenoh's own config/certs under
# ${POD_STATE_DIR}/zenoh/...) defaults inside the repo, under compose/state/ —
# gitignored, keeps every path a dev needs to find in one place instead of
# scattered across $HOME. Exported (not just a local default) because
# `docker compose` (invoked later for zenoh-router) needs it in the real
# environment to interpolate ${POD_STATE_DIR} in volume paths — it has no
# access to this script's own defaulting logic.
export POD_STATE_DIR="${POD_STATE_DIR:-$SCRIPT_DIR/compose/state}"
# Host-launched bridges read the same prefix state file the admin writes.
export NAMESPACE_PREFIX_FILE="${POD_STATE_DIR}/namespace-prefix"
export DATA_NAMESPACE_PREFIX_FILE="${POD_STATE_DIR}/data-topic-prefix"
export PYTHONPATH="$COMPOSE_DIR/../transformer:$COMPOSE_DIR/../transformer/control:$COMPOSE_DIR/generated:$COMPOSE_DIR/generated/protocols:$COMPOSE_DIR:$COMPOSE_DIR/control${PYTHONPATH:+:$PYTHONPATH}"   # transformer/: the program shared with the gateway and partners
LOG_DIR="$POD_STATE_DIR/logs"
PID_DIR="$POD_STATE_DIR/.pids"
. "$SCRIPT_DIR/scripts/_zenoh.sh"
LAUNCHER_STATE_FILE="$POD_STATE_DIR/launcher-state.env"
mkdir -p "$LOG_DIR" "$PID_DIR"

# ── Clock: a board with no battery-backed clock boots at 1970 and every certificate then looks not-yet-valid (compose/control/clock_guard.py).
# Sets the clock forward to the last remembered time when it may, otherwise warns; EFDI_CLOCK_STRICT=1 refuses to start while it is still behind.
if command -v python3 >/dev/null 2>&1 && ! _clock="$(python3 "$COMPOSE_DIR/control/clock_guard.py" restore 2>/dev/null)"; then
    printf 'WARNING: the clock is behind the last time this router remembered: %s\n' "$_clock" >&2
    if [[ "${EFDI_CLOCK_STRICT:-0}" == "1" ]]; then
        echo "EFDI_CLOCK_STRICT=1: not starting. Set the date, then start again." >&2
        exit 1
    fi
fi

# ── Ensure venv ────────────────────────────────────────────────────────────
if [[ ! -x "$VENV/bin/python3" ]]; then
    echo "Creating venv at $VENV…"
    python3 -m venv "$VENV"
    pip_dep_args "$SCRIPT_DIR" "$COMPOSE_DIR/requirements.txt"
    "$VENV/bin/python3" -m pip install --quiet "${PIP_DEP_ARGS[@]}"
    echo "Venv ready."
fi
PYTHON="$VENV/bin/python3"
if ! "$PYTHON" -c 'import zenoh' 2>/dev/null; then
    pip_dep_args "$SCRIPT_DIR" "$COMPOSE_DIR/requirements.txt"
    "$PYTHON" -m pip install --quiet "${PIP_DEP_ARGS[@]}"
fi

# ── ANSI colors (only when stdout is a terminal) ───────────────────────────
if [[ -t 1 ]]; then
    R='\033[0m' BOLD='\033[1m' DIM='\033[2m'
    # NATO flag blue #004990: exact on a truecolor terminal, the nearest 256-colour entry (24) on an xterm-256color one, standard blue on a plain console (the Proxmox/Linux console has no 24-bit colour and would show cyan)
    case "${COLORTERM:-}" in *truecolor*|*24bit*) _NB='\033[38;2;0;73;144m' ;; *) if [ "$(tput colors 2>/dev/null || echo 8)" -ge 256 ] 2>/dev/null; then _NB='\033[38;5;24m'; else _NB='\033[0;34m'; fi ;; esac
    GREEN='\033[32m' YELLOW='\033[33m' NATO_BLUE="$_NB"
else
    R='' BOLD='' DIM='' GREEN='' YELLOW='' NATO_BLUE=''
fi

# ── Service registry ───────────────────────────────────────────────────────
# EFDI-Edge is infra-only by design — no protocol translators, bridges, or
# output layers here (see README.md). Those are the parent EFDI pod's job;
# this box is just a Zenoh router plus the control plane that lets the
# central zenoh-gateway/SCOUT configure and restart it remotely.
SERVICES=(
    zenoh
    admin-control
    cert-renewer supervisor presence router-watchdog
    edge-udp-ingress edge-control
    edge-translate
)

# Restore only non-secret launcher choices. Explicit compose/.env values win;
# remembered addresses are fallbacks for values that were left blank there.
# The file is parsed as data, never sourced, so punctuation in a URL cannot be
# evaluated as shell syntax.
REMEMBERED_SERVICES=""
load_launcher_state() {
    [[ -f "$LAUNCHER_STATE_FILE" ]] || return
    local line key val
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%%$'\r'}"
        [[ -z "$line" || "$line" == \#* || "$line" != *=* ]] && continue
        key="${line%%=*}"
        val="${line#*=}"
        case "$key" in
            SELECTED_SERVICES)
                REMEMBERED_SERVICES="$val"
                ;;
        esac
    done < "$LAUNCHER_STATE_FILE"
}

save_launcher_state() {
    local tmp="${LAUNCHER_STATE_FILE}.tmp.$$" selected="" svc key
    for svc in "${SERVICES[@]}"; do
        [[ "${sel[$svc]:-0}" == "1" ]] || continue
        selected+="${selected:+,}$svc"
    done

    umask 077
    {
        printf '# EFDI-Edge launcher memory: service selections only.\n'
        printf 'SELECTED_SERVICES=%s\n' "$selected"
    } > "$tmp"
    mv -f "$tmp" "$LAUNCHER_STATE_FILE"
}

load_launcher_state
RESTORE_ONLY=0
if [[ "${1:-}" == "--restore" ]]; then
    RESTORE_ONLY=1
    export EFDI_NONINTERACTIVE=1
fi

declare -A SVC_CAT=(
    [zenoh]="Infrastructure"
    [admin-control]="Infrastructure"
    [cert-renewer]="Infrastructure"
    [supervisor]="Infrastructure"
    [presence]="Infrastructure"
    [router-watchdog]="Infrastructure"
    [edge-udp-ingress]="Data relay"
    [edge-control]="Infrastructure"
    [edge-translate]="Data relay"
)

declare -A SVC_DESC=(
    [zenoh]="Zenoh message router (Docker, or native zenohd on a Teltonika pod)"
    [admin-control]="Remote control agent — the central zenoh-gateway/SCOUT WebUI talks to this, not a local UI"
    [cert-renewer]="Automatic short-lived transport certificate renewal"
    [supervisor]="Auto-restarts a crashed control-plane process"
    [presence]="Liveliness presence tokens (fabric node visibility in panoscope)"
    [router-watchdog]="Restarts the local Zenoh router if it stops accepting clients (on unless ROUTER_WATCHDOG=0)"
    [edge-udp-ingress]="UDP dump port: every datagram on one LAN port goes into Zenoh unchanged (raw/udp/ingress)"
    [edge-control]="Signed commands from the gateway (status, restart a service) on ctl/cmd"
    [edge-translate]="Optional: translate the raw ASTERIX of this router to SAPIENT, JSON and protobuf here (off unless EDGE_TRANSLATE=1)"
)

# ── Ready check — 0=can start, 1=missing config ───────────────────────────
svc_ready() {
    case "$1" in
        zenoh) return 0 ;;
        admin-control) [[ -n "${ZENOH_ADMIN_SECRET_KEY:-}" || -n "${EFDI_CONTROL_TOKEN:-}" ]] ;;
        cert-renewer)
            [[ -n "${EFDI_STEP_CA_URL:-}" &&
               "${EFDI_STEP_CA_URL}" == https://* &&
               -f "${EFDI_STEP_RENEW_CERT_PATH:-${EFDI_CERT_DIR}/${PARTNER_NAMESPACE}-cert.pem}" &&
               -f "${EFDI_STEP_RENEW_KEY_PATH:-${EFDI_CERT_DIR}/${PARTNER_NAMESPACE}-key.pem}" ]]
            ;;
        presence|edge-udp-ingress) [[ -n "${PARTNER_NAMESPACE:-}" ]] ;;
        edge-translate) [[ "${EDGE_TRANSLATE:-0}" == "1" && -n "${PARTNER_NAMESPACE:-}" ]] ;;
        edge-control) [[ -n "${PARTNER_NAMESPACE:-}" && -r "${EDGE_CONTROL_ROOT:-${EFDI_CERT_DIR}/efdi-ca-root.pem}" ]] ;;
        router-watchdog) [[ "${ROUTER_WATCHDOG:-1}" != "0" ]] ;;
        *)        return 0 ;;
    esac
}

# Short config note shown in status column when not ready
svc_hint() {
    case "$1" in
        *) echo "" ;;
    esac
}

# Canonical form of an absolute path (symlinks resolved, the file need not exist); anything else unchanged. Process paths are
# compared in this form: a service started before the install folder moved keeps the old path in its command line, and the old
# path is a symlink to the new one (gateway4, 2026-12-10: /home/gateway4/efdi-router -> /gateway). An exact string match took
# such a process for a stranger, so start.sh launched a second copy of every service and stop.sh could not stop the first.
_canon() {
    if [[ "$1" == /* ]]; then realpath -m -- "$1"; else printf '%s\n' "$1"; fi
}

is_bridge_pid() {
    local pid="$1" expected_script="${2:-}" arg compose script_dir want_compose="" want_root=""
    [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null && [[ -r "/proc/$pid/cmdline" ]] || return 1
    compose=$(_canon "$COMPOSE_DIR"); script_dir=$(_canon "${SCRIPT_DIR:-}")
    # The expected path goes through the same _canon: a transformer route runs compose/../transformer/main.py, which is outside
    # compose/ once resolved (and the venv python3 resolves to /usr/bin), so both compose/ and transformer/ count as ours.
    [[ -n "$expected_script" ]] && { want_compose=$(_canon "$COMPOSE_DIR/$expected_script"); want_root=$(_canon "${SCRIPT_DIR:-}/$expected_script"); }
    local efdi_process=1
    while IFS= read -r -d '' arg; do
        arg=$(_canon "$arg")
        if [[ -n "$expected_script" ]]; then
            [[ "$arg" == "$want_compose" || "$arg" == "$want_root" ]] && return 0
        elif [[ "$arg" == "$compose/"* || "$arg" == "$script_dir/transformer/"* ]]; then
            return 0
        fi
        [[ "$arg" == "$compose/"* || "$arg" == "$script_dir/transformer/"* ]] && efdi_process=0
    done < "/proc/$pid/cmdline"
    # A service's implementation may change during an upgrade (for example, a
    # service's script moving between layers/ and bridges/). Treat
    # the PID-file's still-live EFDI process as running until an explicit stop
    # or restart removes it; otherwise a normal launcher run can duplicate the
    # same Zenoh subscriber.
    [[ "$efdi_process" == "0" ]]
}

# True when some OTHER service's pidfile already claims this PID. Kept from
# the parent EFDI repo's start.sh: there, several services run the SAME
# script with different arguments (e.g. one ASTERIX category translator per
# --category), so a bare script match isn't enough to decide ownership. No
# service here currently shares a script, but a future protocol addition
# might, so this stays rather than being cut only to be re-added later.
pid_claimed_by_other() {
    local candidate="$1" own_file="$2" other other_pid
    for other in "$PID_DIR"/*.pid; do
        [[ -f "$other" && "$other" != "$own_file" ]] || continue
        IFS= read -r other_pid < "$other" || continue
        [[ "$other_pid" == "$candidate" ]] && return 0
    done
    return 1
}

pid_has_args() {
    local pid="$1"
    shift
    local expected arg found
    local -a actual=()
    [[ -r "/proc/$pid/cmdline" ]] || return 1
    while IFS= read -r -d '' arg; do
        actual+=("$arg")
    done < "/proc/$pid/cmdline"
    for expected in "$@"; do
        [[ -n "$expected" ]] || continue
        found=1
        for arg in "${actual[@]}"; do
            if [[ "$arg" == "$expected" ]]; then
                found=0
                break
            fi
        done
        (( found == 0 )) || return 1
    done
}

is_running() {
    local f="$PID_DIR/$1.pid" pid cmd live_pid
    if [[ "$1" == "edge-translate" && -z "${2:-}" ]]; then      # one process per ASTERIX category: running when any of them is
        local child_file
        for child_file in "$PID_DIR"/edge-translate-cat*.pid; do
            [[ -e "$child_file" ]] || continue
            child_file="${child_file##*/}"
            is_running "${child_file%.pid}" && return 0
        done
        return 1
    fi
    if [[ -f "$f" ]]; then
        IFS= read -r pid < "$f"
        # A PID another service already owns is not this service's process; the
        # pidfile is stale from a previous mis-adoption. Fall through to the
        # scan below rather than reporting a sibling's process as ours.
        if ! pid_claimed_by_other "$pid" "$f" &&
           is_bridge_pid "$pid" "${2:-}" &&
           pid_has_args "$pid" "${@:3}"; then
            return 0
        fi
    fi
    cmd="${2:-}"
    [[ -n "$cmd" ]] || return 1
    while IFS= read -r live_pid; do
        # Never adopt a process another service started. Without this, the
        # second service sharing a script is reported "already running" and is
        # silently never launched.
        pid_claimed_by_other "$live_pid" "$f" && continue
        if is_bridge_pid "$live_pid" "$cmd" &&
           pid_has_args "$live_pid" "${@:3}"; then
            printf '%s\n' "$live_pid" > "$f"
            return 0
        fi
    done < <(pgrep -f "$cmd" 2>/dev/null || true)
    return 1
}

# Prompt for a single server address (blank to skip). One flat network routed
# entirely over the VPN mesh here, so there's no separate LAN-vs-NetBird
# address to ask for.
#   _prompt_address <label> <addr_var>
_prompt_address() {
    local label="$1" addr_var="$2"
    if [[ "${EFDI_NONINTERACTIVE:-}" == "1" ]]; then
        printf -v "$addr_var" '%s' ""
        return
    fi
    local addr_in
    read -rp "$(printf "  ${BOLD}${label} IP/URL${R} (blank to skip): ")" addr_in
    printf -v "$addr_var" '%s' "$addr_in"
}

# Prompt for a username and password (password input hidden via read -s).
#   _prompt_credentials <label> <user_var> <pass_var>
_prompt_credentials() {
    local label="$1" user_var="$2" pass_var="$3"
    if [[ "${EFDI_NONINTERACTIVE:-}" == "1" ]]; then
        printf -v "$user_var" '%s' ""
        printf -v "$pass_var" '%s' ""
        return
    fi
    local user_in pass_in
    read -rp "$(printf "  ${BOLD}${label} username${R}: ")" user_in
    read -rsp "$(printf "  ${BOLD}${label} password${R}: ")" pass_in
    echo
    printf -v "$user_var" '%s' "$user_in"
    printf -v "$pass_var" '%s' "$pass_in"
}

_prompt_secret() {
    local label="$1" value_var="$2" value
    if [[ "${EFDI_NONINTERACTIVE:-}" == "1" ]]; then
        printf -v "$value_var" '%s' ""
        return
    fi
    read -rsp "$(printf "  ${BOLD}%s${R} (blank to skip): " "$label")" value
    echo
    printf -v "$value_var" '%s' "$value"
}

# ── Launch helpers ─────────────────────────────────────────────────────────
# Nearly every registered service opens a Zenoh session within its first few
# lines (protocols.gateway.open_session()) and, until this existed, each one
# discovered a not-yet-ready router the hard way: a failed connect, then its
# own internal "retry in 10s" loop, logged as an alarming-looking error. The
# launcher's own `zenoh)` case already waits up to 20s for the router's
# Docker healthcheck before this function is ever reached *when start.sh
# drives the whole startup sequence itself* — but at least one other,
# unidentified mechanism can also launch these same services at boot
# (confirmed live on the sibling EFDI pod: every native service already
# running within a minute of a VM reboot, with nothing in
# systemd/cron/rc.local/cloud-init/qemu-guest-agent hooks to explain it),
# and that path does not share this ordering. Rather than chase an unknown
# caller, every spawn path converges here — so this is where the wait
# belongs, regardless of who's asking. Cheap when the router's already up
# (one instant TCP connect); only actually waits during the exact startup
# race this is for.
_wait_for_zenoh() {
    local host="127.0.0.1" port="${ZENOH_LOCAL_TCP_PORT:-7448}" waited=0
    while (( waited < 15 )); do
        (exec 3<>"/dev/tcp/$host/$port") 2>/dev/null && { exec 3>&-; return 0; }
        sleep 0.5
        waited=$((waited + 1))
    done
    return 1  # Give up quietly — the service's own reconnect loop is still the backstop.
}

_start() {   # _start <name> <rel-script-path> [args…]
    local name="$1"; shift
    local script="$1"; shift
    local pid_file="$PID_DIR/$name.pid"
    if is_running "$name" "$script" "$@"; then
        printf "  ${DIM}[skip]${R}  %-16s already running (pid %s)\n" "$name" "$(cat "$pid_file")"
        return
    fi
    rm -f "$pid_file"
    _wait_for_zenoh
    ( exec setsid "$PYTHON" "$COMPOSE_DIR/$script" "$@" >> "$LOG_DIR/$name.log" 2>&1 ) &
    echo $! > "$pid_file"
    printf "  ${GREEN}[start]${R} %-16s pid %s\n" "$name" "$!"
}

# Same as _start but execs a native binary directly — no Python interpreter.
# is_bridge_pid() only checks that "$COMPOSE_DIR/$script" appears literally in
# the process's argv, so this is a drop-in for any registered service whose
# implementation isn't a Python script.
_start_bin() {   # _start_bin <name> <rel-binary-path> [args…]
    local name="$1"; shift
    local script="$1"; shift
    local pid_file="$PID_DIR/$name.pid"
    if is_running "$name" "$script" "$@"; then
        printf "  ${DIM}[skip]${R}  %-16s already running (pid %s)\n" "$name" "$(cat "$pid_file")"
        return
    fi
    rm -f "$pid_file"
    _wait_for_zenoh
    ( cd "$(dirname "$COMPOSE_DIR/$script")" && exec setsid "$COMPOSE_DIR/$script" "$@" >> "$LOG_DIR/$name.log" 2>&1 ) &
    echo $! > "$pid_file"
    printf "  ${GREEN}[start]${R} %-16s pid %s\n" "$name" "$!"
}

launch() {
    local name="$1"
    case "$name" in

        zenoh)
            if [[ "$(zenoh_mode)" == native ]]; then
                printf "  ${GREEN}[start]${R} zenohd (native)\n"
                zenoh_native_up || printf "  ${YELLOW}[warn]${R}  zenohd did not start — see %s/zenoh.log\n" "$LOG_DIR"
                return
            fi
            if docker compose -f "$SCRIPT_DIR/compose/docker-compose.yml" ps zenoh-router \
                    --format "{{.Status}}" 2>/dev/null | grep -q "healthy\|Up"; then
                printf "  ${DIM}[skip]${R}  zenoh-router already running\n"
            else
                printf "  ${GREEN}[start]${R} zenoh-router (Docker)\n"
                docker compose -f "$SCRIPT_DIR/compose/docker-compose.yml" up -d zenoh-router
                printf "  Waiting for zenoh-router"
                for _ in $(seq 1 20); do
                    sleep 1
                    if docker compose -f "$SCRIPT_DIR/compose/docker-compose.yml" ps zenoh-router \
                            --format "{{.Status}}" 2>/dev/null | grep -q "healthy"; then
                        echo " OK"; return
                    fi
                    printf "."
                done
                echo " (timeout — continuing)"
            fi
            ;;

        admin-control)
            if [[ -z "${ZENOH_ADMIN_SECRET_KEY:-}" && -z "${EFDI_CONTROL_TOKEN:-}" ]]; then
                printf "  ${YELLOW}[skip]${R}  admin-control requires ZENOH_ADMIN_SECRET_KEY or EFDI_CONTROL_TOKEN\n"
                return 1
            fi
            if is_running "admin-control" "control/admin_control.py"; then
                printf "  ${DIM}[skip]${R}  %-16s already running (pid %s)\n" "admin-control" "$(cat "$PID_DIR/admin-control.pid")"
                return
            fi
            rm -f "$PID_DIR/admin-control.pid"
            ( exec setsid "$PYTHON" "$COMPOSE_DIR/control/admin_control.py" \
                >> "$LOG_DIR/admin-control.log" 2>&1 ) &
            echo $! > "$PID_DIR/admin-control.pid"
            printf "  ${GREEN}[start]${R} %-16s pid %s\n" "admin-control" "$!"
            ;;

        supervisor)
            if is_running "supervisor" "control/supervisor.py"; then
                printf "  ${DIM}[skip]${R}  %-16s already running (pid %s)\n" "supervisor" "$(cat "$PID_DIR/supervisor.pid")"
                return
            fi
            rm -f "$PID_DIR/supervisor.pid"
            ( exec setsid "$PYTHON" "$COMPOSE_DIR/control/supervisor.py" \
                >> "$LOG_DIR/supervisor.log" 2>&1 ) &
            echo $! > "$PID_DIR/supervisor.pid"
            printf "  ${GREEN}[start]${R} %-16s pid %s\n" "supervisor" "$!"
            ;;

        presence)
            _start presence control/presence.py
            ;;

        router-watchdog)
            _start router-watchdog control/router_watchdog.py
            ;;

        edge-control)
            _start edge-control control/edge_control.py
            ;;

        edge-udp-ingress)
            _start edge-udp-ingress bridges/edge_udp_ingress_bridge.py
            ;;

        edge-translate)
            # Optional: the ASTERIX translators of the gateway, unchanged, read this router's own raw ASTERIX and publish each
            # object as SAPIENT, JSON and protobuf (the router stays send-only). Needs the protobuf compiler, installed on first use.
            local category
            "$PYTHON" -c 'import grpc_tools.protoc' 2>/dev/null ||
                "$PYTHON" -m pip install --quiet -r "$COMPOSE_DIR/requirements-translate.txt"
            EFDI_PROTOC_PYTHON="$PYTHON" "$SCRIPT_DIR/scripts/generate-protobuf.sh" >/dev/null
            for category in $(printf '%s' "${EDGE_TRANSLATE_CATEGORIES:-34,48}" | tr ',' ' '); do
                [[ "$category" =~ ^[0-9]+$ ]] || continue
                _start "edge-translate-cat${category}" ../transformer/main.py "cat${category}@zenoh"
            done
            ;;

        cert-renewer)
            local renew_cert renew_key renew_root renew_url
            renew_cert="${EFDI_STEP_RENEW_CERT_PATH:-${EFDI_CERT_DIR}/${PARTNER_NAMESPACE}-cert.pem}"
            renew_key="${EFDI_STEP_RENEW_KEY_PATH:-${EFDI_CERT_DIR}/${PARTNER_NAMESPACE}-key.pem}"
            renew_root="${EFDI_STEP_RENEW_ROOT_PATH:-${POD_STATE_DIR}/pki/step-ca/certs/root_ca.crt}"
            renew_url="$EFDI_STEP_CA_URL"
            if [[ -z "$renew_url" || "$renew_url" != https://* ]]; then
                printf "  ${YELLOW}[skip]${R}  cert-renewer requires an https:// EFDI_STEP_CA_URL\n"
                return 1
            fi
            export EFDI_STEP_RENEW_RUNTIME_CERT_PATH="${EFDI_STEP_RENEW_RUNTIME_CERT_PATH:-${POD_STATE_DIR}/zenoh/tls/router-cert.pem}"
            if is_running "cert-renewer" "scripts/pki/renew-step-identities.sh"; then
                printf "  ${DIM}[skip]${R}  %-16s already running (pid %s)\n" "cert-renewer" "$(cat "$PID_DIR/cert-renewer.pid")"
                return
            fi
            ( exec setsid "$SCRIPT_DIR/scripts/pki/renew-step-identities.sh" --daemon \
                "$renew_url" "$renew_root" "$renew_cert:$renew_key" \
                >> "$LOG_DIR/cert-renewer.log" 2>&1 ) &
            echo $! > "$PID_DIR/cert-renewer.pid"
            printf "  ${GREEN}[start]${R} %-16s pid %s\n" "cert-renewer" "$!"
            ;;


    esac
}

# Prerequisite report for the admin-control agent, one line per service:
#
#   <name><TAB>ready|blocked<TAB><hint>
#
# The web UI needs to know that a service cannot start BEFORE offering a Start
# button, otherwise an unconfigured service spawns, exits immediately and shows
# up as CRASHED with no reason. That answer lives in svc_ready/svc_hint, and
# re-implementing those tables in Python would leave two copies to drift apart,
# so the agent asks this script instead. Reporting only — starts nothing.
if [[ "${1:-}" == "--check-all" ]]; then
    for svc in "${SERVICES[@]}"; do
        if svc_ready "$svc"; then
            printf '%s\tready\t%s\n' "$svc" "$(svc_hint "$svc")"
        else
            printf '%s\tblocked\t%s\n' "$svc" "$(svc_hint "$svc")"
        fi
    done
    exit 0
fi

# Non-interactive entrypoint used by the localhost admin-control agent.  It
# reuses the exact same launch table as the human menu, including environment
# validation and PID handling, without opening a terminal prompt.
if [[ "${1:-}" == "--service" ]]; then
    requested="${2:-}"
    for svc in "${SERVICES[@]}"; do
        if [[ "$svc" == "$requested" ]]; then
            launch "$requested"
            exit $?
        fi
    done
    echo "Unknown service: $requested" >&2
    exit 2
fi

# ── Interactive menu ───────────────────────────────────────────────────────
declare -A sel

select_service() {
    local service="$1"
    sel[$service]=1
}

# update.sh records what was running before it stopped everything; those come back even if the saved selection lacks them.
[[ -n "${EFDI_RESTORE_RUNNING:-}" ]] && REMEMBERED_SERVICES="${REMEMBERED_SERVICES:+$REMEMBERED_SERVICES,}$EFDI_RESTORE_RUNNING"

# Restore the last valid selection. On first use, default to every infra
# service — there's nothing optional left to opt out of on this box.
for svc in "${SERVICES[@]}"; do sel[$svc]=0; done
restored=0
if [[ -n "$REMEMBERED_SERVICES" ]]; then
    IFS=',' read -r -a remembered_services <<< "$REMEMBERED_SERVICES"
    for remembered in "${remembered_services[@]}"; do
        for svc in "${SERVICES[@]}"; do
            if [[ "$remembered" == "$svc" ]]; then
                sel[$svc]=1
                restored=1
                break
            fi
        done
    done
fi
# A previous `run.sh all` or manual native-process start may have launched
# services that are not yet present in launcher memory. Show those processes as
# selected too, then persist the merged set after this run. This keeps the menu
# faithful to the actual PID-managed runtime instead of merely labeling an
# unchecked item as RUNNING.
for svc in "${SERVICES[@]}"; do
    if is_running "$svc"; then
        sel[$svc]=1
        restored=1
    fi
done
if (( restored == 0 )); then
    for svc in "${SERVICES[@]}"; do
        sel[$svc]=1
    done
fi
# The web UI's native-process control plane is always kept selected so an old
# launcher-state file cannot leave Runtime Control disconnected after upgrade.
sel[admin-control]=1
sel[supervisor]=1
svc_ready cert-renewer && sel[cert-renewer]=1 || true

draw_menu() {
    clear
    printf "${BOLD}╔══════════════════════════════════════════════════════════════════╗${R}\n"
    printf "${BOLD}║        EFDI-Edge Launcher  —  select services to start           ║${R}\n"
    printf "${BOLD}╚══════════════════════════════════════════════════════════════════╝${R}\n"

    local prev_cat="" idx=0
    for svc in "${SERVICES[@]}"; do
        (( idx++ ))
        local cat="${SVC_CAT[$svc]}"

        if [[ "$cat" != "$prev_cat" ]]; then
            printf "\n  ${NATO_BLUE}${BOLD}%s${R}\n" "$cat"
            printf "  ${DIM}──────────────────────────────────────────────────────────${R}\n"
            prev_cat="$cat"
        fi

        # Status
        local stat scol
        if is_running "$svc"; then
            stat="RUNNING" scol="$GREEN"
        elif svc_ready "$svc"; then
            stat="ready" scol="$DIM"
        else
            stat="$(svc_hint "$svc")" scol="$YELLOW"
        fi

        # Checkbox
        local chk ccol
        if [[ "${sel[$svc]}" == "1" ]]; then chk="✓" ccol="$GREEN"
        else chk=" " ccol="$DIM"; fi

        printf "  ${DIM}[%2d]${R} ${ccol}[%s]${R} %-16s ${DIM}%-42s${R}  ${scol}%s${R}\n" \
            "$idx" "$chk" "$svc" "${SVC_DESC[$svc]}" "$stat"
    done

    printf "\n  ${DIM}──────────────────────────────────────────────────────────────${R}\n"
    printf "  ${DIM}Toggle: type number(s)   a=select all   n=clear all   q=quit${R}\n"
    printf "  ${DIM}Press Enter with no input to start the selected services.${R}\n\n"
}

change_selection=1
if (( RESTORE_ONLY == 1 )); then
    change_selection=0
fi
if (( restored == 1 )) && [[ -t 0 ]]; then
    draw_menu
    printf "  ${GREEN}Saved selection restored.${R} Auto-starting in 5 seconds.\n"
    printf "  Press ${BOLD}c${R} to change settings, ${BOLD}q${R} to quit, or Enter to start now: "
    saved_action=""
    if read -r -t 5 saved_action; then
        case "$saved_action" in
            c|C) change_selection=1 ;;
            q|Q) exit 0 ;;
            *)   change_selection=0 ;;
        esac
    else
        echo
        change_selection=0
    fi
fi

while (( change_selection == 1 )); do
    draw_menu
    printf "${BOLD}> ${R}"
    read -r input || { echo; exit 0; }

    case "$input" in
        q|Q)
            exit 0
            ;;
        a|A)
            for svc in "${SERVICES[@]}"; do
                svc_ready "$svc" && select_service "$svc" || true
            done
            ;;
        n|N)
            for svc in "${SERVICES[@]}"; do sel[$svc]=0; done
            ;;
        "")
            # Confirm at least one selected
            any=0
            for svc in "${SERVICES[@]}"; do [[ "${sel[$svc]}" == "1" ]] && { any=1; break; }; done
            if (( any == 0 )); then
                printf "\n  ${YELLOW}Nothing selected — pick at least one service.${R}\n"
                sleep 1
                continue
            fi
            break
            ;;
        *)
            # Toggle by number (space-separated)
            for tok in $input; do
                if [[ "$tok" =~ ^[0-9]+$ ]] && (( tok >= 1 && tok <= ${#SERVICES[@]} )); then
                    svc="${SERVICES[$((tok-1))]}"
                    [[ "${sel[$svc]}" == "1" ]] && sel[$svc]=0 || select_service "$svc"
                fi
            done
            ;;
    esac
done

# ── Start ──────────────────────────────────────────────────────────────────
printf "\n${BOLD}Starting selected services…${R}\n\n"

for svc in "${SERVICES[@]}"; do
    [[ "${sel[$svc]}" == "1" ]] || continue
    launch "$svc"
done

save_launcher_state

printf "\n${BOLD}Done.${R}  Logs → ${LOG_DIR}/   Stop → ./stop.sh\n"
