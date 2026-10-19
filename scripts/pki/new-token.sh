#!/usr/bin/env bash
# Make a one-time token that lets one machine request its certificate from the step-ca. Run it where the step CLI is installed and the
# CA can be reached, by whoever holds the provisioner's password: it asks for it (or reads EFDI_STEP_PROVISIONER_PASSWORD_FILE).
#
# usage: new-token.sh <ca-url> <root-fingerprint> <name> [provisioner]
#
# The certificate is made for <name>. To make it valid for other names too (this machine's IP address or hostname, for example), list
# them in EFDI_STEP_EXTRA_SANS, comma-separated: EFDI_STEP_EXTRA_SANS=192.168.1.5,router.example new-token.sh ...
#
# Prints only the token on stdout (valid for a few minutes, usable once, good for this name only). Give it to the machine, which runs
# scripts/pki/request-cert.sh or answers the installer's prompt with it. The provisioner is EFDI_STEP_PROVISIONER or efdi@example.com.
set -euo pipefail

if [[ $# -lt 3 || $# -gt 4 ]]; then
    echo "usage: $0 <ca-url> <root-fingerprint> <name> [provisioner]" >&2
    exit 2
fi
CA_URL="${1%/}"
FINGERPRINT="$(echo "$2" | tr -d ':' | tr 'A-F' 'a-f')"
NAME="$3"
PROVISIONER="${4:-${EFDI_STEP_PROVISIONER:-efdi@example.com}}"
[[ "$CA_URL" == https://* ]] || { echo "the CA URL must use HTTPS" >&2; exit 2; }
[[ "$FINGERPRINT" =~ ^[0-9a-f]{64}$ ]] || { echo "the fingerprint must be 64 hex digits (sha256 of the root certificate)" >&2; exit 2; }
[[ "$NAME" =~ ^[A-Za-z0-9._-]{1,64}$ ]] || { echo "invalid name (letters, digits, . _ - only)" >&2; exit 2; }
command -v step >/dev/null 2>&1 || { echo "the step CLI is required here (https://smallstep.com/docs/step-cli/installation)" >&2; exit 2; }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
step ca root "$WORK/root.pem" --ca-url "$CA_URL" --fingerprint "$FINGERPRINT" --force >/dev/null \
    || { echo "could not fetch the CA root, or it does not match the fingerprint" >&2; exit 1; }
SAN_ARGS=(--san "$NAME")
if [[ -n "${EFDI_STEP_EXTRA_SANS:-}" ]]; then
    IFS=',' read -r -a _extra <<< "$EFDI_STEP_EXTRA_SANS"
    for _name in "${_extra[@]}"; do
        [[ "$_name" =~ ^[A-Za-z0-9._:-]{1,253}$ ]] || { echo "invalid name in EFDI_STEP_EXTRA_SANS: $_name" >&2; exit 2; }
        SAN_ARGS+=(--san "$_name")
    done
fi
PASSWORD_ARGS=()
[[ -z "${EFDI_STEP_PROVISIONER_PASSWORD_FILE:-}" ]] || PASSWORD_ARGS=(--provisioner-password-file "$EFDI_STEP_PROVISIONER_PASSWORD_FILE")
step ca token "$NAME" "${SAN_ARGS[@]}" --provisioner "$PROVISIONER" --ca-url "$CA_URL" --root "$WORK/root.pem" "${PASSWORD_ARGS[@]}"
