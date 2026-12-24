#!/usr/bin/env bash
# Start one native service cut off from the rest of the machine. The launcher (start.sh) and the gateway's console agent start every
# service through it (the same file in EFDI-Gateway and EFDI-Edge):
#   scripts/confine.sh <service> <command> [args...]
#
# The services parse data from outside. The user they run as is in the docker group, and whoever reaches Docker is root. So a service gets:
#   no Docker and no other socket (/run is empty), no sudo (no new privileges), no admin secrets (environment, compose/.env*), no signing keys,
#   and a read-only disk except the few state files that services write themselves.
# The process id and the command line stay what they were, so the pid files and stop.sh work as before.
# health.sh fails when a running service is not cut off.
set -euo pipefail

self="$(readlink -f "${BASH_SOURCE[0]}")"
root="${self%/scripts/confine.sh}"

if [ "${1:-}" != --inside ]; then
    case "$1" in
        # These start, stop and update the others, or restart containers: they need Docker. None of them reads data from outside;
        # edge-control (on an edge router) runs only commands the gateway signed.
        admin-control|supervisor|router-watchdog|cert-renewer|swarm-cert-renewer|edge-control) shift; exec "$@" ;;
    esac
    if ! unshare --user --map-current-user --keep-caps --mount true 2>/dev/null; then
        echo "confine.sh: this system allows no user namespaces: $1 runs without its limits (health.sh reports it)" >&2
        shift; exec setpriv --no-new-privs -- "$@"
    fi
    exec unshare --user --map-current-user --keep-caps --mount -- bash "$self" --inside "$@"
fi

shift; service="$1"; shift
state="$(readlink -f "${POD_STATE_DIR:-$root/compose/state}")"
where="$PWD"

writable() { mount --bind "$1" "$1"; mount -o remount,bind,rw "$1"; }
read_only() {                             # another program may replace or remove the file at this moment
    local tries=300                       # a few seconds on a busy machine: every program writes its state right after a start of everything
    while [ $((tries--)) -gt 0 ]; do
        [ -e "$1" ] || return 0
        if mount --bind "$1" "$1" 2>/dev/null && mount -o remount,bind,ro "$1" 2>/dev/null; then return 0; fi
    done
    echo "confine.sh: $1 cannot be made read-only" >&2; return 1
}
hidden()   { [ ! -d "$1" ] || mount -t tmpfs -o size=1m,mode=755 none "$1"; }

resolver="$(readlink -f /etc/resolv.conf || true)"
[[ "$resolver" != /run/* ]] || lookup="$(cat "$resolver")"

mount -o remount,bind,ro=recursive /
mount -t tmpfs -o mode=1777 none /tmp
mount -t tmpfs -o size=1m,mode=755 none /run
if [ -n "${lookup:-}" ]; then mkdir -p "${resolver%/*}"; printf '%s\n' "$lookup" > "$resolver"; fi
[ ! -d /dev/shm ] || writable /dev/shm
[[ "$root/" == "${HOME:-/}"/* || "$state/" == "${HOME:-/}"/* ]] || hidden "$HOME"
for backup in "$root"/backup*; do hidden "$backup"; done

# compose/ holds the settings file with every password. Hiding that file alone is not enough: the console replaces it on each save, and a file
# put in its place is visible again. So the folder is made anew with only the program in it.
mkdir /tmp/.compose
mount --bind "$root/compose" /tmp/.compose
mount -t tmpfs -o size=1m,mode=755 none "$root/compose"
for item in /tmp/.compose/{bridges,protocols,layers,control,generated*,schemas,venv,state,*.py}; do
    here="$root/compose/${item##*/}"
    if [ -L "$item" ]; then cp -P "$item" "$here"
    elif [ -d "$item" ]; then mkdir "$here"; mount --bind "$item" "$here" || [ ! -e "$item" ]      # gone since: an old generated.*
    elif [ -f "$item" ]; then : > "$here"; mount --bind "$item" "$here"
    fi
done
certs="${EFDI_CERT_DIR:-}"                    # the gateway's own certificate and key: only a bridge that dials another router over TLS needs them
if [ "$service" = asterix-bridge ] && [ -n "$certs" ]; then
    if [[ "$certs" == "$root/compose"/* ]] && [ -d "/tmp/.compose/${certs#"$root/compose/"}" ]; then
        mkdir -p "$certs"; mount --bind "/tmp/.compose/${certs#"$root/compose/"}" "$certs"
    fi
elif [ -n "$certs" ]; then hidden "$certs"
fi
mount -o remount,bind,ro "$root/compose"      # bind: a full remount fails in a Linux container
umount /tmp/.compose
rmdir /tmp/.compose

if [ -d "$state" ]; then
    writable "$state"
    for entry in "$state"/* "$state"/.[!.]*; do
        if [ ! -e "$entry" ] || [ -L "$entry" ]; then continue; fi
        case "${entry##*/}" in
            stats|region-geometry|peers|video-klv) continue ;;                                        # written by services
            dangausakis-zones.json*|neptun-published.json*|war-status.json*|ntfy-status.json*|tak-*.json*) continue ;;
            zenoh-admin|zenoh-admin-data) hidden "$entry"; continue ;;
            pki) [ "$service" = ntfy-alerts ] || { hidden "$entry"; continue; } ;;                    # it reads the signer's end date
            zenoh) [ "$service" != sitaware-nvg-bridge ] || continue ;;                               # it keeps its list of drawn items there
        esac
        read_only "$entry"
    done
    hidden "$state/zenoh/tls"                 # its key signs the commands to the edge routers
    [ ! -d "$state/integrations/radar" ] || writable "$state/integrations/radar"                      # the radar positions a translator learns
fi
# The start CA's key (BUNDLE_DIR/ca) signs identities: no service reads it.
for dir in "${BUNDLE_DIR:-}" "${EFDI_CERT_DIR:+${EFDI_CERT_DIR%/*}}" "$state/certs"; do
    [ -z "$dir" ] || hidden "$dir/ca"
done
[ "$service" != mediamtx ] || writable "$root/compose/bridges/vendors/mediamtx/recordings"

for name in $(compgen -e); do
    case "$name" in ZENOH_ADMIN_*|EFDI_CONTROL_TOKEN|OIDC_*|BACKUP_*|NETBIRD_SETUP_KEY) unset "$name" ;; esac
done
export XDG_CACHE_HOME=/tmp      # GStreamer and others keep a cache; the home folder is not there
cd "$where" 2>/dev/null || cd "$root"      # again: the folder as it is now; one inside the home folder is not there any more
exec setpriv --no-new-privs --inh-caps=-all --ambient-caps=-all --bounding-set=-all -- "$@"
