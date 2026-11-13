#!/usr/bin/env bash
# Build an unattended Debian 13 installer ISO for bare-metal (or VM) edge routers from the official netinst ISO.
#   provision/make-installer.sh --iso debian-13.5.0-amd64-netinst.iso --disk /dev/sda --hostname site-a-02-edge --ssh-key ~/.ssh/id_ed25519.pub \
#       [--netbird-key-file FILE] [--console-password-hash-file FILE] [--netbird-url URL] [--timezone Europe/Vilnius] [--ip 192.0.2.50/24 --gateway 192.0.2.1 [--dns IP]] [--out installer.iso]
# --console-password-hash-file: a crypted hash (make one with `mkpasswd -m yescrypt`) that lets `debian` log in at the keyboard and screen only; SSH password
# login stays off. Without it no account has a password. Keep the plain password in your password manager (a break-glass per site), never in a file here.
# THE BOOTED INSTALLER ERASES --disk WITHOUT ASKING. The disk is a required argument on purpose: check it matches the machine.
# Boot it from USB/CD and leave. It reboots into the installed system (remove the stick). Verify the netinst ISO against Debian's SHA256SUMS first.
# The NetBird setup key is read from a file, ends up in the ISO (treat the ISO as a secret, delete it after use) and is removed by the first boot.
# Use a ONE-TIME (or short-lived) setup key per edge.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
iso=""; disk=""; host=""; pub=""; nbkey=""; nburl="https://netbird.example.org"; tz="Europe/Vilnius"; out="installer.iso"; ip=""; gw=""; dns=""; pwhash=""
while [ $# -gt 0 ]; do
    case "$1" in
        --iso) iso="$2"; shift 2 ;;
        --disk) disk="$2"; shift 2 ;;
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
[ -f "$iso" ] || { echo "--iso: netinst ISO not found" >&2; exit 2; }
[[ "$disk" =~ ^/dev/[a-z0-9/_-]+$ ]] || { echo "--disk is required (for example /dev/sda or /dev/nvme0n1): it will be erased" >&2; exit 2; }
[[ "$host" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,62}$ ]] || { echo "--hostname: letters, digits and hyphens only" >&2; exit 2; }
[ -f "$pub" ] || { echo "--ssh-key: public key file not found" >&2; exit 2; }
key="$(head -n 1 "$pub")"
[[ "$key" =~ ^(ssh-ed25519|ssh-rsa|ecdsa-sha2-[a-z0-9]+)\ [A-Za-z0-9+/=]+(\ [A-Za-z0-9@._-]+)?$ ]] || { echo "--ssh-key: not a public key (give the .pub file; no quotes or odd characters in the comment)" >&2; exit 2; }
[[ "$nburl" =~ ^https://[A-Za-z0-9.:/-]+$ ]] || { echo "--netbird-url must be https://..." >&2; exit 2; }
[[ "$tz" =~ ^[A-Za-z0-9_/+-]+$ ]] || { echo "--timezone: invalid" >&2; exit 2; }
if [ -n "$ip" ]; then
    if ! [[ "$ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}/[0-9]{1,2}$ && "$gw" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; then echo "--ip needs a.b.c.d/nn and --gateway a.b.c.d" >&2; exit 2; fi
    dns="${dns:-$gw}"; [[ "$dns" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || { echo "--dns must be an address" >&2; exit 2; }
fi
for c in xorriso cpio gzip python3 base64; do command -v "$c" >/dev/null 2>&1 || { echo "$c is required" >&2; exit 2; }; done
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
umask 077
python3 - "$here" "$tmp/preseed.cfg" "$disk" "$host" "$key" "$tz" "$nburl" "$nbkey" "$ip" "$gw" "$dns" "$pwhash" <<'PY'
import base64, ipaddress, pathlib, re, sys
here, dest, disk, host, key, tz, url, nbkey, ip, gw, dns, pwhash = sys.argv[1:13]
here = pathlib.Path(here)
join = (here / "join-mesh.sh").read_text().replace("@HOSTNAME@", host).replace("@NETBIRD_URL@", url)
unit = (here / "efdi-join-mesh.service").read_text()
b64 = lambda s: base64.b64encode(s.encode()).decode()
if ip:
    net = ipaddress.ip_interface(ip)
    network = ("d-i netcfg/disable_autoconfig boolean true\nd-i netcfg/get_ipaddress string %s\nd-i netcfg/get_netmask string %s\n"
               "d-i netcfg/get_gateway string %s\nd-i netcfg/get_nameservers string %s\nd-i netcfg/confirm_static boolean true"
               % (net.ip, net.netmask, gw, dns))
else:
    network = "d-i netcfg/choose_interface select auto"
key_step = ""
if nbkey:
    secret = pathlib.Path(nbkey).read_text().strip()
    if not secret or any(c in secret for c in "\n\r'\"\\ "):
        sys.exit("--netbird-key-file: empty or unusable key")
    key_step = "echo '%s' > /target/root/.netbird-setup-key; chmod 600 /target/root/.netbird-setup-key; \\\n    " % secret
crypted = "!"
if pwhash:
    crypted = pathlib.Path(pwhash).read_text().strip()
    if not re.fullmatch(r"\$(y|6|5)\$[A-Za-z0-9./$,=-]{8,200}", crypted):
        sys.exit("--console-password-hash-file: not a crypted hash (expected $y$..., $6$... or $5$...; make one with mkpasswd -m yescrypt)")
s = (here / "preseed.cfg.tmpl").read_text()
for a, b in (("@KEY_STEP@", key_step), ("@PASSWORD_CRYPTED@", crypted), ("@NETWORK@", network), ("@JOIN_B64@", b64(join)), ("@UNIT_B64@", b64(unit)), ("@DISK@", disk),
             ("@HOSTNAME@", host), ("@SSH_PUBKEY@", key), ("@TIMEZONE@", tz)):
    s = s.replace(a, b)
pathlib.Path(dest).write_text(s)
PY
# Put the preseed into the installer's initrd and make both boot menus (BIOS and UEFI) start the unattended install at once.
xorriso -osirrox on -indev "$iso" -extract /install.amd/initrd.gz "$tmp/initrd.gz" -extract /install.amd/vmlinuz "$tmp/vmlinuz" >/dev/null 2>&1 || { echo "this does not look like a Debian amd64 netinst ISO (no /install.amd)" >&2; exit 2; }
chmod u+w "$tmp/initrd.gz"
mkdir "$tmp/rd"; cp "$tmp/preseed.cfg" "$tmp/rd/preseed.cfg"
(cd "$tmp/rd" && echo preseed.cfg | cpio -H newc -o --quiet | gzip -9 > "$tmp/preseed.cpio.gz")
cat "$tmp/initrd.gz" "$tmp/preseed.cpio.gz" > "$tmp/initrd.new"
cat > "$tmp/grub.cfg" <<'G'
set default=0
set timeout=3
menuentry "EFDI edge: unattended install (ERASES THE DISK)" {
    linux /install.amd/vmlinuz auto=true priority=critical file=/preseed.cfg --- quiet
    initrd /install.amd/initrd.gz
}
G
cat > "$tmp/isolinux.cfg" <<'G'
default efdi
prompt 0
timeout 30
label efdi
    kernel /install.amd/vmlinuz
    append auto=true priority=critical file=/preseed.cfg initrd=/install.amd/initrd.gz --- quiet
G
rm -f "$out"
xorriso -indev "$iso" -outdev "$out" -boot_image any replay -joliet on \
    -map "$tmp/initrd.new" /install.amd/initrd.gz -map "$tmp/grub.cfg" /boot/grub/grub.cfg -map "$tmp/isolinux.cfg" /isolinux/isolinux.cfg \
    -commit >/dev/null 2>&1 || { echo "writing the ISO failed" >&2; exit 1; }
chmod 600 "$out"
echo "installer written: $out (hostname $host, ERASES $disk${nbkey:+, contains a NetBird setup key: treat as a secret})"
