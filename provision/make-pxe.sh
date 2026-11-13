#!/usr/bin/env bash
# Set up network boot (PXE) for ONE machine: the same unattended Debian 13 install as make-installer.sh, without a USB stick.
#   provision/make-pxe.sh --netboot netboot.tar.gz --tftp-root /srv/tftp --http-root /srv/http --server http://10.0.0.5:8080 \
#       --mac aa:bb:cc:dd:ee:ff --disk /dev/sda --hostname HOST-01 --ssh-key ~/.ssh/id_ed25519.pub [options of make-installer.sh]
#   provision/make-pxe.sh --remove --tftp-root /srv/tftp --http-root /srv/http --mac aa:bb:cc:dd:ee:ff
# It only writes files. You run the DHCP/TFTP server (dnsmasq, docs) and an HTTP server for --http-root yourself.
# Per machine it writes: <http-root>/<mac-with-dashes>.cfg (the preseed; holds the NetBird key and the password hash: mode 600, so the HTTP server must run as the user that runs this script, or give the file to its group with chmod 640; serve it only on a trusted network),
#   <tftp-root>/debian-installer/amd64/pxelinux.cfg/01-<mac> (BIOS) and <tftp-root>/debian-installer/amd64/grub/mac/<mac>.cfg (UEFI).
# A machine whose MAC has no entry gets Debian's normal interactive menu: nothing is erased. A machine WITH an entry is erased without asking, so run
# --remove as soon as it has installed (the installer powers the machine off when done, so it does not reinstall itself in the meantime).
# The network setting comes from DHCP (PXE needs it anyway): give the machine a DHCP reservation for a fixed address; --ip is not available here.
# Other options (--netbird-key-file --netbird-url --timezone --console-password-hash-file --interface --mirror --mirror-dir --proxy --reboot-when-done)
# are passed to make-installer.sh. Get netboot.tar.gz from deb.debian.org/debian/dists/trixie/main/installer-amd64/current/images/netboot/ and check it
# against the SHA256SUMS next to it.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
netboot=""; tftp=""; http=""; server=""; mac=""; remove=0; pass=(); disk=""; host=""; pub=""
while [ $# -gt 0 ]; do
    case "$1" in
        --netboot) netboot="$2"; shift 2 ;;
        --tftp-root) tftp="$2"; shift 2 ;;
        --http-root) http="$2"; shift 2 ;;
        --server) server="$2"; shift 2 ;;
        --mac) mac="$2"; shift 2 ;;
        --remove) remove=1; shift ;;
        --disk) disk="$2"; pass+=("$1" "$2"); shift 2 ;;
        --hostname) host="$2"; pass+=("$1" "$2"); shift 2 ;;
        --ssh-key) pub="$2"; pass+=("$1" "$2"); shift 2 ;;
        --ip|--gateway|--dns) echo "$1 is not used with PXE: the address comes from DHCP (give the machine a reservation)" >&2; exit 2 ;;
        --netbird-key-file|--netbird-url|--timezone|--console-password-hash-file|--interface|--mirror|--mirror-dir|--proxy) pass+=("$1" "$2"); shift 2 ;;
        --reboot-when-done) pass+=("$1"); shift ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done
[[ "$mac" =~ ^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$ ]] || { echo "--mac: the machine's MAC address, aa:bb:cc:dd:ee:ff" >&2; exit 2; }
mac="$(printf '%s' "$mac" | tr 'A-F' 'a-f')"; dashed="${mac//:/-}"
[ -d "$tftp" ] || { echo "--tftp-root: directory not found" >&2; exit 2; }
[ -d "$http" ] || { echo "--http-root: directory not found" >&2; exit 2; }
amd="$tftp/debian-installer/amd64"
if [ "$remove" = 1 ]; then
    rm -f "$http/$dashed.cfg" "$amd/pxelinux.cfg/01-$dashed" "$amd/grub/mac/$mac.cfg"
    echo "removed the entry for $mac (a machine with that MAC gets the normal Debian menu again)"
    exit 0
fi
[[ "$server" =~ ^http://[A-Za-z0-9.-]+(:[0-9]{1,5})?$ ]] || { echo "--server: the URL the installer fetches the preseed from, http://host[:port] (the HTTP server for --http-root)" >&2; exit 2; }
if [ -z "$disk" ] || [ -z "$host" ] || [ -z "$pub" ]; then echo "--disk, --hostname and --ssh-key are required (as for make-installer.sh)" >&2; exit 2; fi
# 1. The netboot files, once.
if [ ! -f "$amd/linux" ]; then
    [ -f "$netboot" ] || { echo "--netboot: netboot.tar.gz not found (and $tftp has no netboot files yet)" >&2; exit 2; }
    tar -xzf "$netboot" -C "$tftp"
fi
if [ ! -f "$amd/linux" ] || [ ! -f "$amd/initrd.gz" ] || [ ! -f "$amd/grub/grub.cfg" ]; then echo "$tftp does not look like Debian's netboot tree" >&2; exit 2; fi
# 2. The preseed for this machine (mode 600: it can hold a key and a password hash; the TFTP files below stay readable for the TFTP server, they hold no secret).
( umask 077; "$here/make-installer.sh" --preseed-only "$http/$dashed.cfg" "${pass[@]}" )
# hostname= is needed here: the network comes up before the preseed is fetched, so the preseed hostname is too late (seen on a real PXE install: the machine kept "debian").
cmdline="auto=true priority=critical hostname=$host url=$server/$dashed.cfg --- quiet"
# 3. BIOS: pxelinux reads pxelinux.cfg/01-<mac> before the default menu.
mkdir -p "$amd/pxelinux.cfg"
cat > "$amd/pxelinux.cfg/01-$dashed" <<P
default efdi
prompt 0
timeout 100
label efdi
    kernel debian-installer/amd64/linux
    append initrd=debian-installer/amd64/initrd.gz $cmdline
P
# 4. UEFI: GRUB gets one extra file per MAC, found through net_default_mac; the stock menu stays for every other machine.
mkdir -p "$amd/grub/mac"
cat > "$amd/grub/mac/$mac.cfg" <<G
set timeout=10
menuentry "Unattended install of $host (ERASES THE DISK)" {
    linux /debian-installer/amd64/linux $cmdline
    initrd /debian-installer/amd64/initrd.gz
}
G
if ! grep -q 'efdi-per-mac' "$amd/grub/grub.cfg"; then
    {
        cat <<'H'
# efdi-per-mac: a machine with its own file under mac/ boots that entry
if [ -f $prefix/mac/$net_default_mac.cfg ]; then
    configfile $prefix/mac/$net_default_mac.cfg
fi
H
        cat "$amd/grub/grub.cfg"
    } > "$amd/grub/grub.cfg.new"
    mv "$amd/grub/grub.cfg.new" "$amd/grub/grub.cfg"
fi
echo "PXE entry written for $mac ($host, ERASES $disk). Boot the machine from the network. When it has installed, run: $0 --remove --tftp-root $tftp --http-root $http --mac $mac"
