#!/usr/bin/env bash
# Write an installer ISO (from make-installer.sh) to a USB stick, safely, and check what was written.
#   sudo provision/write-usb.sh --iso installer.iso [--device /dev/sdX] [--confirm-device /dev/sdX]
# Without --device it lists the USB disks it would accept and lets you pick one by number (needs a terminal).
# THE WHOLE STICK IS ERASED. It refuses a device that is not a USB disk, holds the running system, or is too small. Mounted partitions of the stick are unmounted AFTER you confirm (never forced). Without --confirm-device it
# shows the device (size, model) and asks you to type WIPE <device>; with --confirm-device (repeat the same path) it does not ask, for scripts.
# After writing it reads the stick back and compares it with the ISO. Needs root (it writes a block device): run it with sudo.
# --to-file is for tests only: the target is a regular file instead of a device.
set -euo pipefail
iso=""; dev=""; confirm=""; tofile=0
while [ $# -gt 0 ]; do
    case "$1" in
        --iso) iso="$2"; shift 2 ;;
        --device) dev="$2"; shift 2 ;;
        --confirm-device) confirm="$2"; shift 2 ;;
        --to-file) tofile=1; shift ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done
[ -f "$iso" ] || { echo "--iso: file not found" >&2; exit 2; }
size="$(stat -c %s "$iso")"
# mounted_parts DEVICE: the partitions of the device that are mounted (they are unmounted after you confirm, before writing).
mounted_parts() { lsblk -nrpo NAME,MOUNTPOINTS "$1" | awk 'NF>1{print $1}'; }
# usb_problem DEVICE: prints why the device cannot be used and returns 1, or prints nothing and returns 0.
usb_problem() {
    local d="$1" type tran rootsrc devsize
    [ -b "$d" ] || { echo "$d is not a block device"; return 1; }
    type="$(lsblk -dno TYPE "$d")"; tran="$(lsblk -dno TRAN "$d")"
    [ "$type" = disk ] || { echo "$d is a $type, not a whole disk (use /dev/sdX, not /dev/sdX1)"; return 1; }
    [ "$tran" = usb ] || { echo "$d is not a USB disk (transport: ${tran:-none})"; return 1; }
    rootsrc="$(findmnt -no SOURCE / 2>/dev/null || true)"
    if [ -n "$rootsrc" ] && lsblk -nrso NAME "$rootsrc" 2>/dev/null | grep -qx "$(basename "$d")"; then echo "$d holds the running system"; return 1; fi
    devsize="$(blockdev --getsize64 "$d")"
    [ "$devsize" -ge "$size" ] || { echo "$d ($devsize bytes) is smaller than the ISO ($size bytes)"; return 1; }
    return 0
}
if [ "$tofile" != 1 ]; then
    [ "$(id -u)" = 0 ] || { echo "run with sudo: writing a block device needs root" >&2; exit 2; }
    if [ -z "$dev" ]; then
        [ -t 0 ] || { echo "--device is required when there is no terminal to ask on" >&2; exit 2; }
        cands=()
        while read -r name; do if usb_problem "/dev/$name" >/dev/null; then cands+=("/dev/$name"); fi; done < <(lsblk -dno NAME,TYPE | awk '$2=="disk"{print $1}')
        [ "${#cands[@]}" -gt 0 ] || { echo "no usable USB stick found (plugged in? unmounted? at least $size bytes?)" >&2; exit 2; }
        echo "USB disks that can be written (the ISO is $size bytes):"
        i=1; for c in "${cands[@]}"; do printf '  %d) %s  %s%s\n' "$i" "$c" "$(lsblk -dno SIZE,MODEL "$c" | xargs)" "$([ -n "$(mounted_parts "$c")" ] && echo '  [mounted: will be unmounted]')"; i=$((i + 1)); done
        read -r -p "Number of the stick to ERASE (anything else cancels): " pick
        if ! [[ "$pick" =~ ^[0-9]+$ ]] || [ "$pick" -lt 1 ] || [ "$pick" -gt "${#cands[@]}" ]; then echo "cancelled" >&2; exit 1; fi
        dev="${cands[$((pick - 1))]}"
    fi
    [[ "$dev" =~ ^/dev/[a-z0-9/_-]+$ ]] || { echo "--device: a block device such as /dev/sdb (find the stick with: lsblk -o NAME,SIZE,MODEL,TRAN)" >&2; exit 2; }
    reason="$(usb_problem "$dev")" || { echo "$reason; refusing" >&2; exit 2; }
    echo "Target: $dev  $(lsblk -dno SIZE,MODEL,SERIAL "$dev" | xargs)"
    if [ -n "$(mounted_parts "$dev")" ]; then echo "Mounted partitions on it (unmounted after you confirm): $(mounted_parts "$dev" | xargs)"; fi
else
    [ -n "$dev" ] || { echo "--device: the target file" >&2; exit 2; }
    [ -f "$dev" ] || [ ! -e "$dev" ] || { echo "--to-file: not a regular file" >&2; exit 2; }
fi
if [ -n "$confirm" ]; then
    [ "$confirm" = "$dev" ] || { echo "--confirm-device must repeat the --device path exactly" >&2; exit 2; }
else
    read -r -p "This ERASES $dev. Type WIPE $dev to continue: " typed
    [ "$typed" = "WIPE $dev" ] || { echo "cancelled" >&2; exit 1; }
fi
if [ "$tofile" != 1 ]; then
    for part in $(mounted_parts "$dev"); do
        umount "$part" || { echo "could not unmount $part (something has files open on it): close it and run again; nothing was written" >&2; exit 1; }
    done
    if [ -n "$(mounted_parts "$dev")" ]; then echo "$dev is still mounted; nothing was written" >&2; exit 1; fi
fi
if [ "$tofile" = 1 ]; then cp "$iso" "$dev"
else dd if="$iso" of="$dev" bs=4M conv=fsync status=progress; fi
sync
cmp -n "$size" "$iso" "$dev" || { echo "READ-BACK DIFFERS: the stick is not a good copy, do not use it" >&2; exit 1; }
echo "written and verified: $dev ($size bytes). Remove the stick."
