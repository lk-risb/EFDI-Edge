#!/usr/bin/env bash
# Enrol a fresh, minimal Debian machine as an EFDI edge with ONE enrollment code.
#
#   sudo scripts/bootstrap.sh <code-file>      (or EFDI_ENROLL_CODE=..., or the hidden prompt)
#   scripts/bootstrap.sh --check <code-file>   validate the code and print the plan; changes nothing, no root needed
#
# The code is made centrally by scripts/pki/make-enroll-code.sh for ONE device name. It is base64 of a JSON object:
#   {"v":1, "name":"<x>-edge", "expires":<unix time>,
#    "netbird": {"url":"https://...", "key":"<one-off NetBird setup key>"},
#    "ca": {"url":"https://<ca>:9000", "fingerprint":"<sha256 of the root, 64 hex>", "token":"<one-time step-ca token>"},
#    "allow": ["tcp/22", "udp/50000"]}          (optional: inbound ports opened to private ranges and NetBird; default as shown)
# Nothing secret is written in this script: the setup key and the token are one-time, bound to the name, and expire; a used or
# expired code is worth nothing. Keep the code private until it is used (USB stick or typed), then it is spent.
#
# Steps (each stops the script on failure, with the reason):
#   1. firewall first (nftables, inbound default deny): the machine is reachable from the internet before anything else runs
#   2. join NetBird with the one-off key (scripts/_netbird.sh: signed apt repo, identity check)
#   3. trust the CA by the fingerprint in the code, make a key here (it never leaves the machine), get the certificate with the token
#   4. hand over to scripts/install.sh when EFDI_BOOTSTRAP_INSTALL=1 (unattended), else print the command
#   5. self-check
# Tests: tests/test_bootstrap.py (--check, code validation).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
ID_DIR="${EFDI_IDENTITY_DIR:-/etc/efdi/identity}"
CHECK_ONLY=0
if [[ "${1:-}" == "--check" ]]; then CHECK_ONLY=1; shift; fi

die() { echo "bootstrap: $*" >&2; exit 1; }

read_code() {
    if [[ -n "${1:-}" && "$1" != "-" ]]; then [[ -r "$1" ]] || die "cannot read $1"; tr -d ' \n\r\t' <"$1"
    elif [[ -n "${EFDI_ENROLL_CODE:-}" ]]; then printf %s "$EFDI_ENROLL_CODE" | tr -d ' \n\r\t'
    elif [[ "${1:-}" == "-" ]]; then tr -d ' \n\r\t'
    else local c; read -rsp "Enrollment code: " c; echo >&2; printf %s "$c" | tr -d ' \n\r\t'; fi
}

# decode + validate; prints shell-safe KEY=VALUE lines (values base64-wrapped so nothing is ever evaluated)
parse_code() {
    python3 -I -c '
import base64, binascii, json, re, sys, time
raw = sys.stdin.read().strip()
try:
    c = json.loads(base64.b64decode(raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=False))
except (binascii.Error, ValueError) as e:
    sys.exit("the enrollment code is not valid (%s)" % type(e).__name__)
def need(cond, msg):
    if not cond: sys.exit(msg)
need(isinstance(c, dict) and c.get("v") == 1, "unknown code version")
name = c.get("name", "")
need(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}-edge", name or ""), "the name must be lower case and end in -edge")
exp = c.get("expires")
need(isinstance(exp, int) and exp > time.time(), "the enrollment code has expired: ask for a new one")
nb, ca = c.get("netbird") or {}, c.get("ca") or {}
need(str(nb.get("url", "")).startswith("https://"), "the NetBird URL must use https")
need(re.fullmatch(r"[A-Za-z0-9-]{8,128}", nb.get("key", "") or ""), "the NetBird setup key is missing or malformed")
need(str(ca.get("url", "")).startswith("https://"), "the CA URL must use https")
need(re.fullmatch(r"[0-9a-f]{64}", str(ca.get("fingerprint", "")).lower().replace(":", "")), "the CA fingerprint must be 64 hex digits")
need(re.fullmatch(r"[A-Za-z0-9._-]{20,8192}", ca.get("token", "") or ""), "the CA token is missing or malformed")
allow = c.get("allow", ["tcp/22", "udp/50000"])
need(isinstance(allow, list) and all(re.fullmatch(r"(tcp|udp)/[0-9]{1,5}", a) and 0 < int(a.split("/")[1]) < 65536 for a in allow),
     "allow must be a list like [\"tcp/22\", \"udp/50000\"]")
enc = lambda v: base64.b64encode(str(v).encode()).decode()
for k, v in (("NAME", name), ("EXPIRES", exp), ("NB_URL", nb["url"].rstrip("/")), ("NB_KEY", nb["key"]),
             ("CA_URL", ca["url"].rstrip("/")), ("CA_FP", ca["fingerprint"].lower().replace(":", "")),
             ("CA_TOKEN", ca["token"]), ("ALLOW", " ".join(allow))):
    print("%s=%s" % (k, enc(v)))
'
}

CODE="$(read_code "${1:-}")"
[[ -n "$CODE" ]] || die "no enrollment code given"
PARSED="$(printf %s "$CODE" | parse_code)" || exit 1
unset CODE
NAME="" EXPIRES="" NB_URL="" NB_KEY="" CA_URL="" CA_FP="" CA_TOKEN="" ALLOW=""   # filled from the code below
while IFS='=' read -r k v; do printf -v "$k" '%s' "$(printf %s "$v" | base64 -d)"; done <<<"$PARSED"
unset PARSED

LEFT=$(( EXPIRES - $(date +%s) ))
echo "Enrollment code for ${NAME}: valid for another $(( LEFT / 60 )) min"
echo "  NetBird: ${NB_URL}   CA: ${CA_URL} (root ${CA_FP:0:16}...)   inbound allowed: ${ALLOW}"
# What the firewall opens for sensors is what the installer listens on.
UDP_INGRESS_PORT="${UDP_INGRESS_PORT:-$(tr ' ' '\n' <<<"$ALLOW" | sed -n 's#^udp/##p' | paste -sd,)}"
export UDP_INGRESS_PORT="${UDP_INGRESS_PORT:-none}"
echo "  sensor ports: ${UDP_INGRESS_PORT}"
if [[ $CHECK_ONLY == 1 ]]; then
    echo "Plan: firewall (inbound default deny) -> NetBird join as ${NAME} -> certificate ${NAME} -> install -> self-check"
    exit 0
fi

[[ $EUID -eq 0 ]] || die "run as root (sudo)"
grep -qi '^ID=debian' /etc/os-release || die "this script is for Debian"
umask 077

# ---- 1. firewall first (its own unit: Debian's /etc/nftables.conf starts with "flush ruleset", which would wipe Docker's and
#      NetBird's rules on any nftables restart, so it is not used)
echo "[1/5] Firewall"
export DEBIAN_FRONTEND=noninteractive
command -v nft >/dev/null || { apt-get update -qq && apt-get install -y -qq nftables >/dev/null; } || die "cannot install nftables"
RULES=""
for a in $ALLOW; do
    RULES+="    ip saddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10 } ${a%/*} dport ${a#*/} accept"$'\n'
done
if [[ -n "${EFDI_BOOTSTRAP_ADMIN_CIDR:-}" ]]; then   # optional: SSH from one public admin range (e.g. 203.0.113.7/32)
    [[ "$EFDI_BOOTSTRAP_ADMIN_CIDR" =~ ^[0-9.]+/[0-9]{1,2}$ ]] || die "EFDI_BOOTSTRAP_ADMIN_CIDR must look like 203.0.113.7/32"
    RULES+="    ip saddr $EFDI_BOOTSTRAP_ADMIN_CIDR tcp dport 22 accept"$'\n'
fi
FW=/etc/efdi/firewall.nft
install -d -m 755 /etc/efdi
cat >"$FW" <<NFT
# EFDI edge: inbound default deny; only the listed ports from private ranges and NetBird (100.64.0.0/10). Written by bootstrap.sh.
table inet efdi_fw
delete table inet efdi_fw
table inet efdi_fw {
  chain input {
    type filter hook input priority 0; policy drop;
    iif lo accept
    ct state established,related accept
    ct state invalid drop
    meta l4proto { icmp, ipv6-icmp } accept
    udp sport 67 udp dport 68 accept
    udp sport 547 udp dport 546 accept
${RULES}  }
}
NFT
nft -c -f "$FW" || die "firewall rules do not validate"
nft -f "$FW"
cat >/etc/systemd/system/efdi-firewall.service <<UNIT
[Unit]
Description=EFDI edge firewall (inbound default deny, table inet efdi_fw)
Before=network-pre.target
Wants=network-pre.target
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f $FW
ExecStop=/usr/sbin/nft delete table inet efdi_fw
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload && systemctl enable efdi-firewall >/dev/null 2>&1
echo "  inbound default deny; allowed from private ranges and NetBird: $ALLOW (an open SSH session stays up)"
if ! { apt-get update -qq && apt-get install -y -qq curl openssl ca-certificates python3 >/dev/null; }; then die "cannot install base tools"; fi

# ---- 2. NetBird
echo "[2/5] NetBird"
# shellcheck source=_netbird.sh
. "$HERE/_netbird.sh"
sudo() { "$@"; }      # _netbird.sh calls sudo; we are already root and minimal Debian has no sudo
PKG_MGR=apt NETBIRD_SETUP_KEY="$NB_KEY" NETBIRD_MGMT_URL="$NB_URL" nb_join "$NAME" || die "NetBird join failed"
unset NB_KEY

# ---- 3. certificate (step-ca HTTP API: no step CLI needed; the key is made here and never leaves)
echo "[3/5] Certificate"
install -d -m 700 "$ID_DIR"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
# the root is fetched once without TLS checks, then trusted ONLY if its SHA-256 equals the fingerprint in the code
curl -fsS -k --retry 3 "$CA_URL/root/$CA_FP" | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["ca"])' >"$TMP/root.pem" \
    || die "cannot fetch the CA root over NetBird ($CA_URL)"
GOT="$(openssl x509 -in "$TMP/root.pem" -outform DER | openssl dgst -sha256 -r | cut -d' ' -f1)"
[[ "$GOT" == "$CA_FP" ]] || die "the CA root does not match the fingerprint in the code (got ${GOT:0:16}...): stop, do not trust this CA"
openssl ecparam -name prime256v1 -genkey -noout -out "$TMP/key.pem"
openssl req -new -key "$TMP/key.pem" -subj "/CN=$NAME" -addext "subjectAltName=DNS:$NAME" -out "$TMP/req.csr" 2>/dev/null
python3 -I -c 'import json,sys; print(json.dumps({"csr": open(sys.argv[1]).read(), "ott": sys.argv[2]}))' "$TMP/req.csr" "$CA_TOKEN" >"$TMP/sign.json"
unset CA_TOKEN
HTTP="$(curl -sS --cacert "$TMP/root.pem" -o "$TMP/signed.json" -w '%{http_code}' -H 'Content-Type: application/json' \
        --data @"$TMP/sign.json" "$CA_URL/1.0/sign")" || die "the CA did not answer"
rm -f "$TMP/sign.json"
[[ "$HTTP" == 200 || "$HTTP" == 201 ]] || die "the CA refused the token (HTTP $HTTP): it may be used or expired, ask for a new code"
python3 -I -c '
import json, sys
d = json.load(open(sys.argv[1]))
chain = d.get("certChain") or [d["crt"], d.get("ca", "")]
open(sys.argv[2], "w").write("".join(chain))' "$TMP/signed.json" "$TMP/cert.pem"
openssl verify -CAfile "$TMP/root.pem" -untrusted "$TMP/cert.pem" "$TMP/cert.pem" >/dev/null || die "the issued certificate does not chain to the root"
install -m 600 "$TMP/key.pem" "$ID_DIR/key.pem"
install -m 644 "$TMP/cert.pem" "$ID_DIR/cert.pem"
install -m 644 "$TMP/root.pem" "$ID_DIR/root.pem"
echo "  certificate $NAME until $(openssl x509 -in "$ID_DIR/cert.pem" -noout -enddate | cut -d= -f2)"

# ---- 4. install
echo "[4/5] Install"
if [[ "${EFDI_BOOTSTRAP_INSTALL:-0}" == 1 && -x "$HERE/install.sh" ]]; then
    EFDI_INSTALL_UNATTENDED=1 EFDI_CERT_DIR="$ID_DIR" "$HERE/install.sh" || die "install.sh failed"
else
    echo "  not run (EFDI_BOOTSTRAP_INSTALL=1 runs it). Next: EFDI_INSTALL_UNATTENDED=1 EFDI_CERT_DIR=$ID_DIR $HERE/install.sh"
fi

# ---- 5. self-check
echo "[5/5] Self-check"
nb_identity_ok "$NAME" || die "NetBird is not connected as $NAME"
echo "  NetBird: connected as $NAME ($(nb_ip))"
openssl x509 -in "$ID_DIR/cert.pem" -noout -checkend 3600 >/dev/null || die "certificate expires within an hour"
echo "  certificate: valid"
nft list table inet efdi_fw >/dev/null || die "firewall table missing"
echo "  firewall: inbound default deny (allowed: $ALLOW)"
echo "Enrolled: $NAME. The gateway admits it once the device is listed as planned/approved."
