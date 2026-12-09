#!/usr/bin/env bash
# Ask the step-ca for this machine's certificate directly, with a one-time token. The private key is made here and never leaves.
#
# usage: request-cert.sh <ca-url> <root-fingerprint> <name> <output-directory>
#
# The token comes from scripts/pki/new-token.sh, run by whoever holds the CA's provisioner password (it is valid for a few minutes and
# works once). Give it in EFDI_STEP_TOKEN or at the hidden prompt. The CA's root certificate is fetched and checked against the
# fingerprint, so nothing is trusted on the way in. The names in the certificate are the ones the token was made for. Writes <name>-cert.pem (certificate, then the intermediate), <name>-key.pem
# (mode 600, not encrypted, as the Zenoh router reads it) and efdi-ca-root.pem into the output directory, which is where install.sh
# looks for them. Set EFDI_STEP_NOT_AFTER (for example 720h) to ask for a longer or shorter life than the CA's default.
# Uses the step CLI if there is one, else a Docker image of it.
set -euo pipefail

if [[ $# -ne 4 ]]; then
    echo "usage: $0 <ca-url> <root-fingerprint> <name> <output-directory>" >&2
    exit 2
fi
CA_URL="${1%/}"
FINGERPRINT="$(echo "$2" | tr -d ':' | tr 'A-F' 'a-f')"
NAME="$3"
OUT="$4"
[[ "$CA_URL" == https://* ]] || { echo "the CA URL must use HTTPS" >&2; exit 2; }
[[ "$FINGERPRINT" =~ ^[0-9a-f]{64}$ ]] || { echo "the fingerprint must be 64 hex digits (sha256 of the root certificate)" >&2; exit 2; }
[[ "$NAME" =~ ^[A-Za-z0-9._-]{1,64}$ ]] || { echo "invalid name (letters, digits, . _ - only)" >&2; exit 2; }
[[ -d "$OUT" ]] || { echo "output directory not found: $OUT" >&2; exit 2; }
command -v openssl >/dev/null 2>&1 || { echo "openssl is required" >&2; exit 2; }
OUT="$(cd "$OUT" && pwd)"

TOKEN="${EFDI_STEP_TOKEN:-}"
if [[ -z "$TOKEN" ]]; then
    read -rsp "step-ca token: " TOKEN
    echo
fi
[[ -n "$TOKEN" ]] || { echo "empty token" >&2; exit 2; }

IMAGE="${EFDI_STEP_CA_IMAGE:-smallstep/step-ca:0.30.2@sha256:a2b17872915c193259b75a5474c398326f41bd199f0842093e52cf4182bc8270}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
WORK="$(mktemp -d "$OUT/.request.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
umask 077

if command -v step >/dev/null 2>&1; then
    STEP=(step)
    P="$WORK"
elif command -v docker >/dev/null 2>&1; then
    STEP=(docker run --rm --network host --user "$(id -u):$(id -g)" -e STEPPATH=/tmp/.step -v "$WORK:/work" --entrypoint step "$IMAGE")
    P=/work
else
    echo "neither the step CLI nor docker is available" >&2
    exit 2
fi

"${STEP[@]}" ca root "$P/root.pem" --ca-url "$CA_URL" --fingerprint "$FINGERPRINT" --force >/dev/null \
    || { echo "could not fetch the CA root, or it does not match the fingerprint" >&2; exit 1; }

NOT_AFTER=()
[[ -z "${EFDI_STEP_NOT_AFTER:-}" ]] || NOT_AFTER=(--not-after "$EFDI_STEP_NOT_AFTER")
"${STEP[@]}" ca certificate "$NAME" "$P/cert.pem" "$P/key.pem" \
    --token "$TOKEN" --ca-url "$CA_URL" --root "$P/root.pem" --force "${NOT_AFTER[@]}" >/dev/null \
    || { echo "the CA refused the request (token expired or used already, or the name is not allowed)" >&2; exit 1; }

openssl verify -untrusted "$WORK/cert.pem" -CAfile "$WORK/root.pem" "$WORK/cert.pem" >/dev/null 2>&1 \
    || { echo "the certificate does not verify against the CA root" >&2; exit 1; }
[[ "$(openssl x509 -in "$WORK/cert.pem" -noout -pubkey | sha256sum)" == "$(openssl pkey -in "$WORK/key.pem" -pubout | sha256sum)" ]] \
    || { echo "the key does not belong to the certificate" >&2; exit 1; }

# Keep whatever is there: certificates already in the directory are copied, not overwritten.
for existing in "$OUT/${NAME}-cert.pem" "$OUT/${NAME}-key.pem" "$OUT/efdi-ca-root.pem"; do
    if [[ -f "$existing" ]]; then
        mkdir -p "$OUT/.replaced-$STAMP"
        cp -a "$existing" "$OUT/.replaced-$STAMP/"
    fi
done
install -m 644 "$WORK/cert.pem" "$OUT/${NAME}-cert.pem"
install -m 600 "$WORK/key.pem" "$OUT/${NAME}-key.pem"
# The Zenoh router runs as uid/gid 10001 (efdi-zenoh-router image): group-readable for it.
chgrp 10001 "$OUT/${NAME}-key.pem" 2>/dev/null && chmod 640 "$OUT/${NAME}-key.pem"
install -m 644 "$WORK/root.pem" "$OUT/efdi-ca-root.pem"
echo "certificate for ${NAME} written to $OUT ($(openssl x509 -in "$OUT/${NAME}-cert.pem" -noout -enddate))"
