#!/usr/bin/env bash
# Build the first-boot seed for a new edge router: an ISO labelled CIDATA that cloud-init reads (NoCloud) on the first boot of a Debian cloud/generic image.
#   provision/make-seed.sh --hostname site-a-02-edge --ssh-key ~/.ssh/id_ed25519.pub [--netbird-key-file FILE] [--console-password-hash-file FILE] [--netbird-url URL] [--timezone Europe/Vilnius]
#                          [--ip 192.0.2.50/24 --gateway 192.0.2.1 [--dns 192.0.2.1]] [--out seed.iso]
# Without --ip the machine asks DHCP.
# The NetBird setup key is read from a file (never an argument), is written into the seed only so that the first boot can use it, and is removed by the first boot.
# Use a ONE-TIME (or short-lived) NetBird setup key per edge. Treat seed.iso with a key in it as a secret: delete it after use.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
host=""; pub=""; nbkey=""; nburl="https://netbird.example.org"; tz="Europe/Vilnius"; out="seed.iso"; ip=""; gw=""; dns=""; pwhash=""
while [ $# -gt 0 ]; do
    case "$1" in
        --hostname) host="$2"; shift 2 ;;
        --ssh-key) pub="$2"; shift 2 ;;
        --netbird-key-file) nbkey="$2"; shift 2 ;;
        --netbird-url) nburl="$2"; shift 2 ;;
        --timezone) tz="$2"; shift 2 ;;
        --ip) ip="$2"; shift 2 ;;
        --gateway) gw="$2"; shift 2 ;;
        --dns) dns="$2"; shift 2 ;;
        --console-password-hash-file) pwhash="$2"; shift 2 ;;
        --out) out="$2"; shift 2 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done
[[ "$host" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,62}$ ]] || { echo "--hostname: letters, digits and hyphens only" >&2; exit 2; }
[ -f "$pub" ] || { echo "--ssh-key: public key file not found" >&2; exit 2; }
key="$(head -n 1 "$pub")"
[[ "$key" =~ ^(ssh-ed25519|ssh-rsa|ecdsa-sha2-[a-z0-9]+)\ [A-Za-z0-9+/=]+(\ .*)?$ ]] || { echo "--ssh-key: not a public key (give the .pub file)" >&2; exit 2; }
[[ "$nburl" =~ ^https://[A-Za-z0-9.:/-]+$ ]] || { echo "--netbird-url must be https://..." >&2; exit 2; }
[[ "$tz" =~ ^[A-Za-z0-9_/+-]+$ ]] || { echo "--timezone: invalid" >&2; exit 2; }
if [ -n "$ip" ]; then
    if ! [[ "$ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}/[0-9]{1,2}$ && "$gw" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; then echo "--ip needs a.b.c.d/nn and --gateway a.b.c.d" >&2; exit 2; fi
    dns="${dns:-$gw}"; [[ "$dns" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || { echo "--dns must be an address" >&2; exit 2; }
fi
command -v xorriso >/dev/null 2>&1 || command -v genisoimage >/dev/null 2>&1 || { echo "xorriso or genisoimage is required" >&2; exit 2; }
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
python3 - "$here/user-data.tmpl" "$tmp/user-data" "$host" "$key" "$tz" "$nburl" "$nbkey" "$here/join-mesh.sh" "$pwhash" <<'PY'
import pathlib, re, sys
tmpl, dest, host, key, tz, url, nbkey, join, pwhash = sys.argv[1:10]
s = pathlib.Path(tmpl).read_text()
login = "    lock_passwd: true\n"
if pwhash:
    crypted = pathlib.Path(pwhash).read_text().strip()
    if not re.fullmatch(r"\$(y|6|5)\$[A-Za-z0-9./$,=-]{8,200}", crypted):
        sys.exit("--console-password-hash-file: not a crypted hash (expected $y$..., $6$... or $5$...; make one with mkpasswd -m yescrypt)")
    login = "    lock_passwd: false\n    passwd: " + crypted + "\n"
extra = ""
if nbkey:
    secret = pathlib.Path(nbkey).read_text().strip()
    if not secret or any(c in secret for c in "\n\r'\"\\"):
        sys.exit("--netbird-key-file: empty or unusable key")
    extra = "  - path: /root/.netbird-setup-key\n    permissions: \"0600\"\n    content: \"" + secret + "\"\n"
script = "".join("      " + line if line.strip() else line for line in pathlib.Path(join).read_text().splitlines(True))
for a, b in (("    lock_passwd: true\n", login), ("@JOIN_SCRIPT@\n", script), ("@NETBIRD_KEY_FILE@\n", extra), ("@HOSTNAME@", host), ("@SSH_PUBKEY@", key), ("@TIMEZONE@", tz), ("@NETBIRD_URL@", url)):
    s = s.replace(a, b)
pathlib.Path(dest).write_text(s)
PY
chmod 600 "$tmp/user-data"
printf 'instance-id: efdi-%s\nlocal-hostname: %s\n' "$host" "$host" > "$tmp/meta-data"
files=("$tmp/user-data" "$tmp/meta-data")
if [ -n "$ip" ]; then
    printf 'version: 2\nethernets:\n  all:\n    match: {name: "e*"}\n    addresses: [%s]\n    routes: [{to: default, via: %s}]\n    nameservers: {addresses: [%s]}\n' "$ip" "$gw" "$dns" > "$tmp/network-config"
    files+=("$tmp/network-config")
fi
rm -f "$out"
if command -v xorriso >/dev/null 2>&1; then
    xorriso -as mkisofs -quiet -output "$out" -volid CIDATA -joliet -rock "${files[@]}"
else
    genisoimage -quiet -output "$out" -volid CIDATA -joliet -rock "${files[@]}"
fi
chmod 600 "$out"
echo "seed written: $out (hostname $host${nbkey:+, with a NetBird setup key: treat as a secret})"
