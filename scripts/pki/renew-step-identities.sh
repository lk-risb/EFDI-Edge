#!/usr/bin/env bash
# The service cert-renewer: scripts/step_ca.py gets the next certificate when it is time, this script gives it to the router and starts the router again.
set -euo pipefail

_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=scripts/_zenoh.sh
. "$_ROOT/scripts/_zenoh.sh"

DAEMON=0
if [[ "${1:-}" == "--daemon" ]]; then
    DAEMON=1
    shift
fi
if [[ $# -ne 3 || -z "${EFDI_STEP_RENEW_RUNTIME_CERT_PATH:-}" ]]; then
    echo "usage: EFDI_STEP_RENEW_RUNTIME_CERT_PATH=<the router's copy> $0 [--daemon] <ca-url> <root-cert> <cert:key>   (EFDI_STEP_CA_URLS: more node CAs)" >&2
    exit 2
fi

# <ca-url> is this node's CA; EFDI_STEP_CA_URLS (space separated) lists the other node CAs. They are tried in order: one that does
# not answer is skipped, the first that answers renews, and its refusal (revoked) is final. Another node CA renews this certificate
# when it has a provisioner of the same name.
# EFDI_RENEW_URLS set: no CA is asked. A router that may not reach one gets a new key and certificate from an efdi-join service.
export EFDI_STEP_CA_URL=$1
ROOT_CERT=$2
CERT=${3%%:*}
KEY=${3#*:}
INTERVAL=${EFDI_STEP_RENEW_CHECK_SECONDS:-900}
RENEW_BEFORE=${EFDI_STEP_RENEW_BEFORE_SECONDS:-}      # empty: when a third of the certificate's life is left
[[ -n "${EFDI_RENEW_URLS:-}" ]] || for url in $EFDI_STEP_CA_URL ${EFDI_STEP_CA_URLS:-}; do [[ "$url" == https://* ]] || { echo "CA URL must use HTTPS" >&2; exit 2; }; done
[[ -f "$ROOT_CERT" ]] || { echo "root certificate not found" >&2; exit 2; }
[[ "$CERT" != "$KEY" && -f "$CERT" && -f "$KEY" ]] || { echo "invalid cert:key pair" >&2; exit 2; }
[[ "$INTERVAL" =~ ^[0-9]+$ && "$INTERVAL" -ge 60 ]] || { echo "renew check interval must be at least 60 seconds" >&2; exit 2; }
[[ -z "$RENEW_BEFORE" || ( "$RENEW_BEFORE" =~ ^[0-9]+$ && "$RENEW_BEFORE" -ge 300 ) ]] || { echo "renew-before interval must be at least 300 seconds" >&2; exit 2; }
CERT=$(readlink -f "$CERT")
KEY=$(readlink -f "$KEY")

renew_once() {
    local used=$EFDI_STEP_RENEW_RUNTIME_CERT_PATH used_key=${EFDI_STEP_RENEW_RUNTIME_KEY_PATH:-} note="$CERT.needs-restart"
    "${EFDI_RENEW_PYTHON:-$_ROOT/compose/venv/bin/python3}" "$_ROOT/scripts/step_ca.py" renew "$ROOT_CERT" "$CERT" "$KEY" || return 1
    # Compared, not taken from the answer above: the power may have gone before the router had its copy. The note stays until the restart worked.
    if ! cmp -s "$CERT" "$used"; then
        : >"$note" || return 1
        if [[ -f "$used_key" ]] && ! cmp -s "$KEY" "$used_key"; then      # a new key too: written into the file, which keeps its group
            cat "$KEY" >"$used_key" || return 1
        fi
        install -m 644 "$CERT" "$used" || return 1                        # public; the router (uid 10001) reads it
    fi
    [[ -e "$note" ]] || return 0
    if [[ "$(zenoh_mode)" == native ]]; then
        zenoh_restart
    else
        docker restart "${ZENOH_ROUTER_CONTAINER:-efdi-edge-zenoh-router}"
    fi >/dev/null || { echo "the router did not restart, trying again" >&2; return 1; }
    rm -f "$note"
    echo "renewed the certificate and restarted the router"
}

if [[ "$DAEMON" == "0" ]]; then
    renew_once
    exit
fi

while true; do
    renew_once || echo "certificate renewal check failed; retrying" >&2
    sleep "$INTERVAL"
done
