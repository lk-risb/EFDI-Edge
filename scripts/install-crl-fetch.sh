#!/usr/bin/env bash
# install-crl-fetch.sh: let this repository's Zenoh router (the gateway's or an edge's) refuse revoked certificates.
#
# zenohd 1.10.2-pq-crl reads transport.link.tls.revocation_list (zenohd-revocation-1.10.2.patch). This installs an hourly systemd
# timer that keeps ${POD_STATE_DIR}/zenoh/tls/crl.pem = the CRL of every node CA and of the root, fetched from the PKI mirrors and
# verified against the EFDI root (scripts/pki/efdi-crl-fetch, the same file as in EFDI-RouterIN and EFDI-RouterOUT). The router
# container (container_name ...zenoh-router in compose/docker-compose.yml) is restarted only when the set of revoked serials changes.
# The router loads the CRLs once its config has revocation_list: the gateway's Config page renders it as soon as crl.pem exists
# (Apply once after the first fetch); an edge's install.sh and update.sh add it with scripts/crl_config.py.
# Same file in EFDI-Gateway and EFDI-Edge (tools/shared-files.txt).
#
# Settings (compose/.env): EFDI_CRL_MIRRORS (space separated, e.g. "http://pki4.example.org http://192.0.2.80"; empty = not installed),
# EFDI_CRL_CAS (needed with mirrors: the site's CAs, the root written root:<name>, for example "root:My-Root-CA ca1 ca2"), EFDI_CRL_ROOT (default ${POD_STATE_DIR}/zenoh/tls/swarm/efdi-ca-root.pem
# when it exists, as on the gateway, else ${POD_STATE_DIR}/zenoh/tls/ca-root.pem, the edge's EFDI root).
#
# Usage: scripts/install-crl-fetch.sh            install (or refresh), run the first fetch, enable the hourly timer
#        scripts/install-crl-fetch.sh --print    print the two unit files, change nothing
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"   # -P: the real folder, also when called through a symlink
UNIT_DIR="${EFDI_SYSTEMD_DIR:-/etc/systemd/system}"
ENV_FILE="$ROOT/compose/.env"
# shellcheck source=scripts/_env.sh
. "$ROOT/scripts/_env.sh"
# Same rule as start.sh: the environment wins, then compose/.env, then the in-repo default.
saved_state="${POD_STATE_DIR:-}" saved_mirrors="${EFDI_CRL_MIRRORS:-}" saved_cas="${EFDI_CRL_CAS:-}" saved_root="${EFDI_CRL_ROOT:-}"
efdi_load_env "$ENV_FILE"
POD_STATE_DIR="${saved_state:-${POD_STATE_DIR:-$ROOT/compose/state}}"
MIRRORS="${saved_mirrors:-${EFDI_CRL_MIRRORS:-}}"
CAS="${saved_cas:-${EFDI_CRL_CAS:-}}"
# A repository that serves one site keeps that site's list in compose/crl-cas.default.
[[ -n "$CAS" || ! -f "$ROOT/compose/crl-cas.default" ]] || CAS="$(<"$ROOT/compose/crl-cas.default")"
DEFAULT_ROOT="$POD_STATE_DIR/zenoh/tls/swarm/efdi-ca-root.pem"
[[ -f "$DEFAULT_ROOT" ]] || DEFAULT_ROOT="$POD_STATE_DIR/zenoh/tls/ca-root.pem"
CA_ROOT="${saved_root:-${EFDI_CRL_ROOT:-$DEFAULT_ROOT}}"
CONTAINER="$(sed -n 's/^[[:space:]]*container_name:[[:space:]]*\([A-Za-z0-9_.-]*zenoh-router\)[[:space:]]*$/\1/p' "$ROOT/compose/docker-compose.yml" | head -1)"
OUT="$POD_STATE_DIR/zenoh/tls/crl.pem"
FETCH="$ROOT/scripts/pki/efdi-crl-fetch"

if [[ -z "$MIRRORS" ]]; then
    echo "install-crl-fetch.sh: EFDI_CRL_MIRRORS is not set in compose/.env; the router checks no CRL (nothing installed)"
    exit 0
fi
if [[ -z "$CAS" ]]; then
    # Until this list became a setting it was fixed here. A router whose installed check uses that list keeps it, written down, so the check goes on.
    before="root:EFDI-Root-CA ca2 ca3 ca4"
    grep -qsF "'$before'" "$UNIT_DIR/efdi-crl-fetch.service" \
        || { echo "install-crl-fetch.sh: set EFDI_CRL_CAS in compose/.env (the names of the CAs whose lists the mirrors hold, the root as root:<name>); nothing installed" >&2; exit 2; }
    CAS="$before"
    if [[ "${1:-}" != "--print" ]]; then
        printf '\nEFDI_CRL_CAS=%s\n' "$CAS" >>"$ENV_FILE"
        echo "install-crl-fetch.sh: EFDI_CRL_CAS=$CAS written to compose/.env"
    fi
fi
case "$OUT$CA_ROOT$FETCH" in
    *[[:space:]]*) echo "install-crl-fetch.sh: a path contains a space; not installed" >&2; exit 2 ;;
esac
for m in $MIRRORS; do
    [[ "$m" =~ ^https?://[A-Za-z0-9.:-]+(/[A-Za-z0-9._/-]*)?$ ]] || { echo "install-crl-fetch.sh: not a mirror URL: $m; not installed" >&2; exit 2; }
done
for n in $CAS; do
    [[ "$n" =~ ^(root:)?[A-Za-z0-9._-]+$ ]] || { echo "install-crl-fetch.sh: not a CA name: $n; not installed" >&2; exit 2; }
done
[[ -n "$CONTAINER" ]] || { echo "install-crl-fetch.sh: no ...zenoh-router container_name in compose/docker-compose.yml; not installed" >&2; exit 2; }

service_text() {
    # systemd expands $ in ExecStart: the container regex's anchor is written $$
    cat <<EOF
# Written by scripts/install-crl-fetch.sh.
[Unit]
Description=Fetch the EFDI CRLs for the $CONTAINER router ($OUT)
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=$FETCH $OUT $CA_ROOT '^$CONTAINER\$\$' '$CAS' $MIRRORS
EOF
}

timer_text() {
    cat <<EOF
# Written by scripts/install-crl-fetch.sh.
[Unit]
Description=Fetch the EFDI CRLs for the $CONTAINER router every hour

[Timer]
OnBootSec=2min
OnUnitActiveSec=1h
RandomizedDelaySec=5min

[Install]
WantedBy=timers.target
EOF
}

if [[ "${1:-}" == "--print" ]]; then
    echo "### $UNIT_DIR/efdi-crl-fetch.service"; service_text
    echo "### $UNIT_DIR/efdi-crl-fetch.timer"; timer_text
    exit 0
fi

command -v systemctl >/dev/null 2>&1 || { echo "install-crl-fetch.sh: no systemd here; the router checks no CRL" >&2; exit 1; }
# shortcut: an edge whose router runs natively (no docker, EFDI_ZENOH_MODE=native) gets no CRL check yet: efdi-crl-fetch restarts
# only containers. Add a restart hook to it when a native edge needs revocation.
command -v docker >/dev/null 2>&1 || { echo "install-crl-fetch.sh: no docker here (native router); the router checks no CRL"; exit 0; }
for t in curl openssl; do
    command -v "$t" >/dev/null 2>&1 || { echo "install-crl-fetch.sh: $t is not installed; the router checks no CRL" >&2; exit 1; }
done
[[ -f "$CA_ROOT" ]] || { echo "install-crl-fetch.sh: no EFDI root at $CA_ROOT (EFDI_CRL_ROOT); not installed" >&2; exit 1; }
SUDO=""
[[ "$(id -u)" -eq 0 ]] || SUDO="sudo"

service_text | $SUDO tee "$UNIT_DIR/efdi-crl-fetch.service" >/dev/null
timer_text | $SUDO tee "$UNIT_DIR/efdi-crl-fetch.timer" >/dev/null
$SUDO systemctl daemon-reload
# The first fetch now (a oneshot: this waits for it), so crl.pem exists before the next Config Apply renders revocation_list.
$SUDO systemctl start efdi-crl-fetch.service \
    || { echo "install-crl-fetch.sh: the first fetch failed (journalctl -u efdi-crl-fetch); the timer retries every hour" >&2; }
$SUDO systemctl enable --now efdi-crl-fetch.timer >/dev/null 2>&1
if [[ -s "$OUT" ]]; then
    echo "install-crl-fetch.sh: efdi-crl-fetch.timer enabled; $OUT holds $(grep -c 'BEGIN X509 CRL' "$OUT") CRLs. The router loads them once its config has revocation_list (gateway: Apply on the Config page; edge: install.sh or update.sh)."
else
    echo "install-crl-fetch.sh: efdi-crl-fetch.timer enabled; no CRL fetched yet"
fi
