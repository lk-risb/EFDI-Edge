#!/usr/bin/env bash
# Make one-time step-ca tokens for several routers at once and print them as YAML for the Ansible vault.
# Run where the step CLI is installed and the CA is reachable (ca1), by whoever holds the provisioner's password: it is asked ONCE
# at a hidden prompt, kept only in a mode-600 temporary file for the run, and deleted on exit. Nothing here is ever given to an agent.
#
# usage: make-fleet-tokens.sh <ca-url> <root-fingerprint> <names-file> [provisioner] > tokens.yml
#   names-file: one router name per line (letters, digits, . _ -; each must end in -edge); blank lines and # comments are ignored
#
# Output (stdout only), ready for group_vars/edges/vault.yml:
#   vault_step_tokens:
#     site-a-01-edge: "<token>"
# Tokens are valid about 5 minutes by default (EFDI_TOKEN_TTL=30m asks for longer, untested against step-ca) and work once: make them for one batch right before the playbook run, then
#   ansible-vault encrypt group_vars/edges/vault.yml
set -euo pipefail

if [[ $# -lt 3 || $# -gt 4 ]]; then
    echo "usage: $0 <ca-url> <root-fingerprint> <names-file> [provisioner]" >&2
    exit 2
fi
CA_URL="${1%/}"
FINGERPRINT="$(echo "$2" | tr -d ':' | tr 'A-F' 'a-f')"
NAMES_FILE="$3"
PROVISIONER="${4:-${EFDI_STEP_PROVISIONER:-efdi@example.com}}"
[[ "$CA_URL" == https://* ]] || { echo "the CA URL must use HTTPS" >&2; exit 2; }
[[ "$FINGERPRINT" =~ ^[0-9a-f]{64}$ ]] || { echo "the fingerprint must be 64 hex digits" >&2; exit 2; }
[[ -r "$NAMES_FILE" ]] || { echo "cannot read $NAMES_FILE" >&2; exit 2; }
command -v step >/dev/null 2>&1 || { echo "the step CLI is required here" >&2; exit 2; }

WORK="$(mktemp -d)"
trap 'rm -r -- "$WORK"' EXIT
chmod 700 "$WORK"
step ca root "$WORK/root.pem" --ca-url "$CA_URL" --fingerprint "$FINGERPRINT" --force >/dev/null \
    || { echo "could not fetch the CA root, or it does not match the fingerprint" >&2; exit 1; }

if [[ -n "${EFDI_STEP_PROVISIONER_PASSWORD_FILE:-}" ]]; then
    PWFILE="$EFDI_STEP_PROVISIONER_PASSWORD_FILE"
else
    read -r -s -p "Provisioner password for $PROVISIONER: " PASSWORD </dev/tty
    echo >&2
    ( umask 077; printf '%s' "$PASSWORD" > "$WORK/pw" )
    unset PASSWORD
    PWFILE="$WORK/pw"
fi

# Optional longer token life (EFDI_TOKEN_TTL=30m): the step CLI (0.30.6 checked) has --not-after for the token's validity. Whether step-ca accepts
# a long-lived token is NOT verified: try one router first. Default: the CLI's own short life (about 5 minutes).
TTL_ARGS=()
[[ -z "${EFDI_TOKEN_TTL:-}" ]] || TTL_ARGS=(--not-after "$EFDI_TOKEN_TTL")

echo "vault_step_tokens:"
count=0
while IFS= read -r line || [[ -n "$line" ]]; do
    name="${line%%#*}"; name="${name//[[:space:]]/}"
    [[ -z "$name" ]] && continue
    [[ "$name" =~ ^[A-Za-z0-9._-]{1,64}$ ]] || { echo "invalid name: $name" >&2; exit 2; }
    [[ "${name,,}" == *-edge ]] || { echo "$name: a router name must end in -edge" >&2; exit 2; }
    token="$(step ca token "$name" --san "$name" --provisioner "$PROVISIONER" --provisioner-password-file "$PWFILE" --ca-url "$CA_URL" --root "$WORK/root.pem" "${TTL_ARGS[@]}")" \
        || { echo "token for $name failed" >&2; exit 1; }
    printf '  %s: "%s"\n' "$name" "$token"
    count=$((count + 1))
done < "$NAMES_FILE"
echo "made $count token(s); valid about 5 minutes; encrypt the file with ansible-vault before it is stored" >&2
