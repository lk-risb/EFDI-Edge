#!/usr/bin/env bash
# Renew step-ca transport identities without requiring step-cli on the host
# (in native Zenoh mode, the Debian pod, the step binary the image carries is used instead of docker).
set -euo pipefail

_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=scripts/_zenoh.sh
. "$_ROOT/scripts/_zenoh.sh"

DAEMON=0
if [[ "${1:-}" == "--daemon" ]]; then
    DAEMON=1
    shift
fi
if [[ $# -lt 3 ]]; then
    echo "usage: $0 [--daemon] <ca-url> <root-cert> <cert:key> [cert:key ...]   (EFDI_STEP_CA_URLS: more node CAs)" >&2
    exit 2
fi

# <ca-url> is this node's CA; EFDI_STEP_CA_URLS (space separated) lists the other node CAs. They are tried in order: one that does
# not answer is skipped, the first that answers renews, and its refusal (revoked) is final. Another node CA renews this certificate
# when it has a provisioner of the same name. Same rule as EFDI-Gateway's copy.
# EFDI_RENEW_URLS set: no CA is asked. A router that may not reach one gets a new key and certificate from an efdi-join service (scripts/step_ca.py).
CA_URL=$1
ROOT_CERT=$2
shift 2
IMAGE=${EFDI_STEP_CA_IMAGE:-smallstep/step-ca:0.30.2@sha256:a2b17872915c193259b75a5474c398326f41bd199f0842093e52cf4182bc8270}
INTERVAL=${EFDI_STEP_RENEW_CHECK_SECONDS:-900}
RENEW_BEFORE=${EFDI_STEP_RENEW_BEFORE_SECONDS:-}      # empty: when a third of the certificate's life is left
CA_URLS="$CA_URL ${EFDI_STEP_CA_URLS:-}"
[[ -n "${EFDI_RENEW_URLS:-}" ]] || for url in $CA_URLS; do [[ "$url" == https://* ]] || { echo "CA URL must use HTTPS" >&2; exit 2; }; done
[[ -f "$ROOT_CERT" ]] || { echo "root certificate not found" >&2; exit 2; }
[[ "$INTERVAL" =~ ^[0-9]+$ && "$INTERVAL" -ge 60 ]] || { echo "renew check interval must be at least 60 seconds" >&2; exit 2; }
[[ -z "$RENEW_BEFORE" || ( "$RENEW_BEFORE" =~ ^[0-9]+$ && "$RENEW_BEFORE" -ge 300 ) ]] || { echo "renew-before interval must be at least 300 seconds" >&2; exit 2; }

third_of_life() {   # seconds; Python reads the dates, because the date command of Busybox and macOS cannot. -I: without the time stamps of start.sh
    openssl x509 -noout -startdate -enddate -in "$1" | python3 -I -c '
import ssl, sys
start, end = (ssl.cert_time_to_seconds(line.strip().partition("=")[2]) for line in sys.stdin)
print((end - start) // 3)' 2>/dev/null
}

step_health() {   # does the CA at $1 answer?
    if [[ "$(zenoh_mode)" == native ]]; then
        step ca health --ca-url "$1" --root "$(readlink -f "$ROOT_CERT")"
    else
        docker run --rm --network host --user "$(id -u):$(id -g)" --entrypoint step \
            -v "$(readlink -f "$ROOT_CERT"):/work/root.pem:ro" "$IMAGE" ca health --ca-url "$1" --root /work/root.pem
    fi
}

step_renew() {   # renew <url> <cert> <key> <new cert>
    if [[ "$(zenoh_mode)" == native ]]; then
        step ca renew --force --out "$4" --ca-url "$1" --root "$(readlink -f "$ROOT_CERT")" "$2" "$3"
    else
        docker run --rm --network host --user "$(id -u):$(id -g)" --group-add 10001 --entrypoint step \
            -v "$(readlink -f "$ROOT_CERT"):/work/root.pem:ro" \
            -v "$(dirname "$2"):/work/certs" \
            -v "$(dirname "$3"):/work/keys:ro" \
            "$IMAGE" ca renew --force --out "/work/certs/$(basename "$4")" \
            --ca-url "$1" --root /work/root.pem \
            "/work/certs/$(basename "$2")" "/work/keys/$(basename "$3")"
    fi
}

renew_once() {
    local rc=0 pair cert key new new_key limit before after url renewed_at pending=()
    for pair in "$@"; do
        cert=${pair%%:*}
        key=${pair#*:}
        [[ "$cert" != "$key" && -f "$cert" && -f "$key" ]] || { echo "invalid cert:key pair" >&2; return 2; }
        cert=$(readlink -f "$cert")
        key=$(readlink -f "$key")
        before=$(sha256sum "$cert" | cut -d' ' -f1)
        if [[ -n "${EFDI_RENEW_URLS:-}" ]]; then
            "${EFDI_RENEW_PYTHON:-$_ROOT/compose/venv/bin/python3}" "$_ROOT/scripts/step_ca.py" renew "$ROOT_CERT" "$cert" "$key" || { rc=1; continue; }
            [[ "$before" == "$(sha256sum "$cert" | cut -d' ' -f1)" ]] || : >"$cert.needs-restart"
            continue
        fi
        new="$(dirname "$cert")/.$(basename "$cert").new"
        limit=${RENEW_BEFORE:-$(third_of_life "$cert" || true)}
        [[ "$limit" =~ ^[0-9]+$ ]] || { echo "cannot read the dates of $cert" >&2; rc=1; continue; }
        if openssl x509 -checkend "$limit" -noout -in "$cert" >/dev/null; then
            continue
        fi
        renewed_at=""
        for url in $CA_URLS; do
            if ! step_health "$url" >/dev/null 2>&1; then
                echo "CA $url is not reachable, trying the next one" >&2
                continue
            fi
            step_renew "$url" "$cert" "$key" "$new" || { rc=1; continue 2; }   # a refusal from a CA that answers is final; the other pairs still count
            chmod 644 "$new"                 # step writes 0600; the router (uid 10001) reads it
            mv -f "$new" "$cert"             # a rename: never half a certificate
            renewed_at=$url
            break
        done
        [[ -n "$renewed_at" ]] || { echo "no CA reachable for $cert" >&2; rc=1; continue; }
        after=$(sha256sum "$cert" | cut -d' ' -f1)
        if [[ "$before" != "$after" ]]; then
            : >"$cert.needs-restart" || pending+=("$cert")      # stays until the restart worked, also over a restart of this script
        fi
    done
    for pair in "$@"; do
        cert=$(readlink -f "${pair%%:*}")
        if [[ -n "${EFDI_RENEW_URLS:-}" && -n "${EFDI_STEP_RENEW_RUNTIME_CERT_PATH:-}" ]] && ! cmp -s "$cert" "$EFDI_STEP_RENEW_RUNTIME_CERT_PATH"; then
            : >"$cert.needs-restart"         # the power went between the new files and the note
        fi
        [[ -e "$cert.needs-restart" ]] && pending+=("$cert") && new_key=$(readlink -f "${pair#*:}")
    done
    if [[ ${#pending[@]} -gt 0 ]]; then
        if [[ -n "${EFDI_STEP_RENEW_RUNTIME_CERT_PATH:-}" ]]; then
            install -m 644 "${pending[-1]}" "$EFDI_STEP_RENEW_RUNTIME_CERT_PATH" || return 1   # public; the router (uid 10001) reads it
            if [[ -n "${EFDI_RENEW_URLS:-}" && -n "${EFDI_STEP_RENEW_RUNTIME_KEY_PATH:-}" ]]; then      # a new key too: written into the file, which keeps its group
                cat "$new_key" >"$EFDI_STEP_RENEW_RUNTIME_KEY_PATH" || return 1
            fi
        fi
        if [[ "$(zenoh_mode)" == native ]]; then
            zenoh_restart >/dev/null || { echo "the router did not restart, trying again" >&2; return 1; }
        else
            docker restart "${ZENOH_ROUTER_CONTAINER:-efdi-edge-zenoh-router}" >/dev/null || { echo "the router did not restart, trying again" >&2; return 1; }
            docker restart "${ZENOH_ADMIN_CONTAINER:-efdi-pod-zenoh-admin}" >/dev/null 2>&1 || true
        fi
        rm -f "${pending[@]/%/.needs-restart}"
        echo "renewed transport identity and restarted certificate consumers"
    fi
    return "$rc"
}

if [[ "$DAEMON" == "0" ]]; then
    renew_once "$@"
    exit
fi

while true; do
    renew_once "$@" || echo "certificate renewal check failed; retrying" >&2
    sleep "$INTERVAL"
done
