#!/bin/sh
# self-destruct-host.sh — damage mitigation for a Teltonika/RutOS router: wipe everything EFDI from the ROUTER HOST and leave a
# readme.txt. POSIX sh for BusyBox (the router has no bash and its find has no -delete). On a plain Linux host, or inside the
# Debian pod, use scripts/self-destruct.sh instead.
#
#   sh self-destruct-host.sh                           DRY RUN: list what would go (the default)
#   sh self-destruct-host.sh --execute                 wipe, after typing "WIPE <hostname>"
#   sh self-destruct-host.sh --execute --confirm "WIPE <hostname>"     the same without a terminal
#
#   --all-docker     remove EVERY container, image, volume and network, not only the EFDI ones
#   --keep-netbird   leave the NetBird identity (/etc/netbird/config.json, /var/lib/netbird/state.json) in place
#   --path DIR       one more directory to remove (may be repeated)
#   --discard DEV    afterwards unmount DEV (for example /dev/mmcblk0p3, the eMMC partition holding Docker's data) and run blkdiscard
#                    on it (a secure discard when the chip supports it): the whole partition is erased, which beats overwriting
#                    files on flash. Only for a partition that holds nothing but EFDI; never the root or /overlay device.
#   --no-system      skip the fixed router paths and the NetBird identity (for testing)
#   --no-docker      skip Docker
#
# Removing the efdi-edge container removes the whole pod filesystem (the repo, the venv, the state and the certificates inside
# it); the host directories bound into it, the VPN bridge directories, EFDI init scripts and the NetBird identity go too. Small
# files are overwritten with zeros first: best effort on eMMC, whose old blocks can survive. Afterwards remove this router's
# peer in the NetBird dashboard and its certificate name from the gateway's Config page.
#
# Only EFDI things: a path is refused when it is a system directory or shallower than three levels (two when it contains "efdi").
EXECUTE=0; CONFIRM=""; ALL_DOCKER=0; KEEP_NB=0; NO_SYSTEM=0; NO_DOCKER=0; EXTRA=""; DISCARD=""
while [ $# -gt 0 ]; do
    case "$1" in
        --execute) EXECUTE=1 ;;
        --confirm) shift; CONFIRM="${1:-}" ;;
        --all-docker) ALL_DOCKER=1 ;;
        --keep-netbird) KEEP_NB=1 ;;
        --no-system) NO_SYSTEM=1 ;;
        --no-docker) NO_DOCKER=1 ;;
        --discard) shift; DISCARD="${1:-}" ;;
        --path) shift; EXTRA="$EXTRA
${1:-}" ;;
        -h|--help) sed -n 2,22p "$0"; exit 0 ;;
        *) echo "self-destruct-host.sh: unknown option $1" >&2; exit 2 ;;
    esac
    shift
done

HOST="$(cat /proc/sys/kernel/hostname 2>/dev/null || hostname)"      # BusyBox on RutOS has no hostname command
PATTERN="${EFDI_SD_CONTAINER_PATTERN:-^efdi}"
IMAGE_PATTERN="${EFDI_SD_IMAGE_PATTERN:-^(efdi|compose-)}"
NOTE_DIR="${EFDI_SD_NOTE_DIR:-/root}"

deletable() {  # deletable <path>
    p="$1"
    case "$p" in /*) ;; *) return 1 ;; esac
    case "/$p/" in */../*) return 1 ;; esac
    real="$(readlink -f -- "$p" 2>/dev/null)" || return 1
    [ -n "$real" ] || return 1
    for d in / /bin /boot /dev /etc /home /lib /media /mnt /opt /overlay /proc /rom /root /run /sbin /srv /sys /tmp /usr /usr/bin \
             /usr/lib /usr/local /usr/local/bin /usr/local/mnt /usr/sbin /var /var/lib /var/log /www /data "${HOME:-/nonexistent}"; do
        [ "$real" = "$d" ] && return 1
        [ "$p" = "$d" ] && return 1
    done
    depth="$(echo "$real" | awk -F/ '{print NF-1}')"
    [ "$depth" -ge 3 ] && return 0
    if [ "$depth" -ge 2 ]; then case "$real" in *[Ee][Ff][Dd][Ii]*) return 0 ;; esac; fi
    return 1
}

TARGETS=""
add_target() {
    p="${1%/}"
    [ -e "$p" ] || return 0
    deletable "$p" || { echo "  skipped (not a safe path): $p"; return 0; }
    case "
$TARGETS
" in *"
$p
"*) return 0 ;; esac
    TARGETS="$TARGETS
$p"
}

if [ "$NO_SYSTEM" = 0 ]; then
    for p in /usr/local/mnt/*/efdi* /usr/local/mnt/*/vpn-bridge /etc/init.d/efdi-* /etc/efdi* /opt/efdi* /var/lib/efdi*; do add_target "$p"; done
fi
OLDIFS="$IFS"; IFS='
'
for p in $EXTRA; do [ -n "$p" ] && add_target "$p"; done
IFS="$OLDIFS"

CONTAINERS=""; IMAGES=""; VOLUMES=""; NETWORKS=""
if [ "$NO_DOCKER" = 0 ] && command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    if [ "$ALL_DOCKER" = 1 ]; then
        CONTAINERS="$(docker ps -aq)"; IMAGES="$(docker images -aq | sort -u)"; VOLUMES="$(docker volume ls -q)"
        NETWORKS="$(docker network ls --format '{{.Name}}' | grep -v -x -e bridge -e host -e none)"
    else
        CONTAINERS="$(docker ps -a --format '{{.Names}}' | grep -E "$PATTERN")"
        for c in $CONTAINERS; do
            IMAGES="$IMAGES
$(docker inspect -f '{{.Image}}' "$c" 2>/dev/null)"
            docker inspect -f '{{range .Mounts}}{{.Type}} {{if eq .Type "volume"}}{{.Name}}{{else}}{{.Source}}{{end}}{{"\n"}}{{end}}' "$c" 2>/dev/null > /tmp/.sd.mounts.$$
            while read -r kind src; do
                case "$kind" in
                    volume) VOLUMES="$VOLUMES
$src" ;;
                    bind) case "$src" in *[Ee][Ff][Dd][Ii]*) add_target "$src" ;; esac ;;
                esac
            done < /tmp/.sd.mounts.$$
            rm -f /tmp/.sd.mounts.$$
        done
        IMAGES="$IMAGES
$(docker images --format '{{.Repository}} {{.ID}}' | grep -E "$IMAGE_PATTERN" | awk '{print $2}')"
        VOLUMES="$VOLUMES
$(docker volume ls -q | grep -E "$PATTERN")"
        NETWORKS="$(docker network ls --format '{{.Name}}' | grep -E "$PATTERN")"
    fi
fi
IMAGES="$(echo "$IMAGES" | sort -u | grep .)"; VOLUMES="$(echo "$VOLUMES" | sort -u | grep .)"

NB_FILES=""
if [ "$KEEP_NB" = 0 ] && [ "$NO_SYSTEM" = 0 ]; then
    for f in /etc/netbird/config.json /var/lib/netbird/state.json; do [ -e "$f" ] && NB_FILES="$NB_FILES $f"; done
fi

echo "self-destruct on $HOST — $([ "$EXECUTE" = 1 ] && echo EXECUTE || echo 'dry run, nothing is changed')"
echo "directories and files:$TARGETS"
echo "containers: $(echo "$CONTAINERS" | tr '\n' ' ')"; echo "images: $(echo "$IMAGES" | tr '\n' ' ')"
echo "volumes: $(echo "$VOLUMES" | tr '\n' ' ')"; echo "networks: $(echo "$NETWORKS" | tr '\n' ' ')"
echo "NetBird identity files:${NB_FILES:- (none)}"
if [ -n "$DISCARD" ]; then
    # refuse anything that is not a block device or holds the running system
    [ -b "$DISCARD" ] || { echo "--discard: $DISCARD is not a block device" >&2; exit 2; }
    real_dev="$(readlink -f "$DISCARD")"
    for mp in / /overlay /rom /boot /tmp; do
        src="$(awk -v m="$mp" '$2 == m {print $1}' /proc/mounts | tail -1)"
        [ -n "$src" ] && [ "$(readlink -f "$src" 2>/dev/null)" = "$real_dev" ] && { echo "--discard: $DISCARD holds $mp" >&2; exit 2; }
    done
    case "$real_dev" in /dev/mmcblk[0-9]p[0-9]*|/dev/sd[a-z][0-9]*|/dev/nvme[0-9]n[0-9]p[0-9]*) ;; *) echo "--discard: $DISCARD is not a partition" >&2; exit 2 ;; esac
    echo "partition to discard afterwards: $DISCARD"
fi
if [ "$EXECUTE" = 0 ]; then echo "Nothing was removed. Run with --execute to wipe."; exit 0; fi

PHRASE="WIPE $HOST"
if [ -n "$CONFIRM" ]; then
    [ "$CONFIRM" = "$PHRASE" ] || { echo "confirm string is not '$PHRASE': nothing removed" >&2; exit 3; }
elif [ -t 0 ]; then
    printf "This cannot be undone. Type '%s' to wipe: " "$PHRASE"; read -r typed
    [ "$typed" = "$PHRASE" ] || { echo "not confirmed: nothing removed"; exit 3; }
else
    echo "no terminal and no --confirm: nothing removed" >&2; exit 3
fi

echo "wiping..."
if [ "$NO_SYSTEM" = 0 ]; then
    for init in /etc/init.d/efdi-*; do [ -x "$init" ] && "$init" stop >/dev/null 2>&1; done
    if [ -n "$NB_FILES" ]; then [ -x /etc/init.d/netbird ] && /etc/init.d/netbird stop >/dev/null 2>&1; fi
fi
# shellcheck disable=SC2086  # the lists hold one id or path per word, none with spaces
[ -n "$CONTAINERS" ] && docker rm -f $CONTAINERS >/dev/null 2>&1
# shellcheck disable=SC2086  # the lists hold one id or path per word, none with spaces
[ -n "$NETWORKS" ] && docker network rm $NETWORKS >/dev/null 2>&1
# shellcheck disable=SC2086  # the lists hold one id or path per word, none with spaces
[ -n "$VOLUMES" ] && docker volume rm -f $VOLUMES >/dev/null 2>&1
# shellcheck disable=SC2086  # the lists hold one id or path per word, none with spaces
if [ -n "$IMAGES" ]; then docker rmi -f $IMAGES >/dev/null 2>&1; docker rmi -f $IMAGES >/dev/null 2>&1; fi

zero_tree() {  # overwrite the small files under $1 with zeros
    find "$1" -xdev -type f -size -2048k 2>/dev/null | while read -r f; do
        size="$(wc -c < "$f" 2>/dev/null)"
        [ "${size:-0}" -gt 0 ] && dd if=/dev/zero of="$f" bs=1024 count=$(( (size + 1023) / 1024 )) conv=notrunc 2>/dev/null
    done
}
# shellcheck disable=SC2086  # the lists hold one id or path per word, none with spaces
for t in $TARGETS $NB_FILES; do
    [ -e "$t" ] || continue
    if [ -d "$t" ] && [ ! -L "$t" ]; then
        zero_tree "$t"
        rm -r -f -- "$t"
    else
        size="$(wc -c < "$t" 2>/dev/null)"
        [ -f "$t" ] && [ "${size:-0}" -gt 0 ] && dd if=/dev/zero of="$t" bs=1024 count=$(( (size + 1023) / 1024 )) conv=notrunc 2>/dev/null
        rm -f -- "$t"
    fi
done
sync
if [ -n "$DISCARD" ]; then
    [ -x /etc/init.d/dockerd ] && /etc/init.d/dockerd stop >/dev/null 2>&1
        while read -r src mp _; do
        [ "$(readlink -f "$src" 2>/dev/null)" = "$real_dev" ] && umount -l "$mp" 2>/dev/null
    done < /proc/mounts
    if blkdiscard -s "$DISCARD" 2>/dev/null; then echo "secure discard of $DISCARD done"
    elif blkdiscard "$DISCARD" 2>/dev/null; then echo "discard of $DISCARD done (the chip has no secure discard)"
    else echo "could not discard $DISCARD (blkdiscard missing or the device refused)"; fi
fi

set -- "ha, gotcha" "you really thought?" "nice try, fam" "syke"
n=$(( $(date +%s) % 4 + 1 ))
line=""; eval "line=\${$n}"
mkdir -p -- "$NOTE_DIR" 2>/dev/null && echo "${line:-syke}" > "$NOTE_DIR/readme.txt"
echo "done. $NOTE_DIR/readme.txt is all that is left."
