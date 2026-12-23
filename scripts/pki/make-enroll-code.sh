#!/usr/bin/env bash
# Make ONE enrollment code for ONE edge device (read by scripts/bootstrap.sh on the device).
# Run it where the step CLI is installed and both the NetBird API and the CA answer, by whoever holds the enrollment provisioner's
# password and a NetBird API token. Neither is ever written here, printed, or given to an agent:
#   - the provisioner password: EFDI_ENROLL_PW_FILE (a mode-600 file) or the hidden prompt
#   - the NetBird API token:    NETBIRD_API_TOKEN_FILE (a mode-600 file) or the hidden prompt
#
# usage: make-enroll-code.sh <name>-edge <netbird-url> <netbird-group> <ca-url> <root-fingerprint> [provisioner] > code.txt
#   netbird-group: the group the device joins (e.g. EDGE)
#   provisioner:   default "edge-enroll" (a JWK provisioner on the node CA that may only issue *-edge names)
#
# The code (stdout only) holds a ONE-OFF NetBird setup key (1 use) and a ONE-TIME step-ca token for that name, both expiring after
# EFDI_ENROLL_TTL (default 24h). Give it to the device on a USB stick or by typing; it is spent once used.
# Note: the token lifetime uses `step ca token --not-after`; check once that the CA accepts a 24h token (the default is 5 min).
set -euo pipefail

[[ $# -ge 5 && $# -le 6 ]] || { echo "usage: $0 <name>-edge <netbird-url> <netbird-group> <ca-url> <root-fingerprint> [provisioner]" >&2; exit 2; }
NAME="$1"; NB_URL="${2%/}"; NB_GROUP="$3"; CA_URL="${4%/}"
FP="$(echo "$5" | tr -d ':' | tr 'A-F' 'a-f')"; PROV="${6:-edge-enroll}"
TTL="${EFDI_ENROLL_TTL:-24h}"
ALLOW="${EFDI_ENROLL_ALLOW:-tcp/22,udp/50000}"      # inbound ports the device's firewall opens: SSH and the sensor ports
[[ "$ALLOW" =~ ^(tcp|udp)/[0-9]{1,5}(,(tcp|udp)/[0-9]{1,5})*$ ]] || { echo "EFDI_ENROLL_ALLOW must look like tcp/22,udp/50000" >&2; exit 2; }
[[ "$NAME" =~ ^[a-z0-9][a-z0-9-]{0,60}-edge$ ]] || { echo "the name must be lower case and end in -edge" >&2; exit 2; }
[[ "$NB_URL" == https://* && "$CA_URL" == https://* ]] || { echo "both URLs must use https" >&2; exit 2; }
[[ "$FP" =~ ^[0-9a-f]{64}$ ]] || { echo "the root fingerprint must be 64 hex digits" >&2; exit 2; }
[[ "$TTL" =~ ^[0-9]+[hm]$ ]] || { echo "EFDI_ENROLL_TTL must look like 24h or 90m" >&2; exit 2; }
for c in step curl python3; do command -v "$c" >/dev/null || { echo "$c is required here" >&2; exit 2; }; done

WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT; umask 077
secret() {   # $1 env var holding a file path, $2 prompt -> path of a mode-600 file with the secret
    local var="$1" f="$WORK/$1"
    if [[ -n "${!var:-}" ]]; then [[ -r "${!var}" ]] || { echo "cannot read ${!var}" >&2; exit 2; }; cp "${!var}" "$f"
    else local s; read -rsp "$2: " s; echo >&2; printf %s "$s" >"$f"; unset s; fi
    [[ -s "$f" ]] || { echo "$2 is empty" >&2; exit 2; }
    echo "$f"
}
PW_FILE="$(secret EFDI_ENROLL_PW_FILE "Enrollment provisioner password")"
API_FILE="$(secret NETBIRD_API_TOKEN_FILE "NetBird API token")"
SECS=$(( ${TTL%[hm]} * $([[ "$TTL" == *h ]] && echo 3600 || echo 60) ))

# 1. one-time step-ca token, bound to the name
step ca root "$WORK/root.pem" --ca-url "$CA_URL" --fingerprint "$FP" --force >/dev/null
TOKEN="$(step ca token "$NAME" --san "$NAME" --provisioner "$PROV" --provisioner-password-file "$PW_FILE" \
         --ca-url "$CA_URL" --root "$WORK/root.pem" --not-after "$TTL")"

# 2. one-off NetBird setup key in the group (the API token is sent in a header file, never on the command line)
printf 'Authorization: Token %s\n' "$(cat "$API_FILE")" >"$WORK/auth.hdr"
GROUP_ID="$(curl -fsS -H @"$WORK/auth.hdr" "$NB_URL/api/groups" | python3 -I -c '
import json, sys
ids = [g["id"] for g in json.load(sys.stdin) if g.get("name") == sys.argv[1]]
if len(ids) != 1: sys.exit("NetBird group %r not found (or not unique)" % sys.argv[1])
print(ids[0])' "$NB_GROUP")"
BODY="$(python3 -I -c 'import json,sys; print(json.dumps({"name": "enroll " + sys.argv[1], "type": "one-off", "usage_limit": 1,
        "expires_in": int(sys.argv[2]), "auto_groups": [sys.argv[3]], "ephemeral": False}))' "$NAME" "$SECS" "$GROUP_ID")"
NB_KEY="$(curl -fsS -H @"$WORK/auth.hdr" -H 'Content-Type: application/json' -d "$BODY" "$NB_URL/api/setup-keys" \
          | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["key"])')"

# 3. pack (stdout only)
python3 -I -c '
import base64, json, sys, time
name, nb_url, nb_key, ca_url, fp, token, secs, allow = sys.argv[1:9]
code = {"v": 1, "name": name, "expires": int(time.time()) + int(secs),
        "netbird": {"url": nb_url, "key": nb_key}, "ca": {"url": ca_url, "fingerprint": fp, "token": token},
        "allow": allow.split(",")}
print(base64.urlsafe_b64encode(json.dumps(code, separators=(",", ":")).encode()).decode().rstrip("="))' \
    "$NAME" "$NB_URL" "$NB_KEY" "$CA_URL" "$FP" "$TOKEN" "$SECS" "$ALLOW"
echo "code for $NAME made: valid ${TTL}, one use" >&2
