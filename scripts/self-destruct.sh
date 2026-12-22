#!/usr/bin/env bash
# self-destruct.sh — damage mitigation: wipe everything EFDI from this device (data, containers, configs, certificates, keys) and
# leave a readme.txt behind. The same file is in EFDI and EFDI-Edge; keep them identical.
#
#   scripts/self-destruct.sh                       DRY RUN: list what would be removed, change nothing (the default)
#   scripts/self-destruct.sh --execute             wipe; asks you to type "WIPE <hostname>" first
#   scripts/self-destruct.sh --execute --confirm "WIPE <hostname>"     the same without a terminal (the confirm string is the safety)
#
#   --all-docker     remove EVERY container, image, volume and network on this host, not only the EFDI ones
#   --keep-netbird   leave the NetBird identity (/etc/netbird/config.json, /var/lib/netbird/state.json) in place
#   --no-system      only the repo, the directories its compose/.env names and the EFDI containers (no fixed system paths, no NetBird)
#   --no-docker      skip Docker
#
# What goes: the repo checkout, POD_STATE_DIR (PKI, certificates, Zenoh storage, admin database, logs, backups), EFDI_DB_DATA_DIR,
# BUNDLE_DIR, BACKUP_DIR, the host directories bound into the removed containers, /var/lib/efdi*, /etc/efdi*, /opt/efdi*, /home/efdi,
# the VPN bridge directories on a router, EFDI init scripts, the EFDI containers with their images, volumes and networks (names
# matching EFDI_SD_CONTAINER_PATTERN, default ^efdi) and, unless --keep-netbird, the NetBird peer identity. Small files (keys,
# certificates, configs) are overwritten with zeros before they are unlinked. That is best effort only: flash storage (eMMC, SSD)
# can keep old blocks, so a stolen device is only safe if its disk is encrypted and the key goes with it.
#
# Afterwards revoke this device: remove its peer in the NetBird dashboard and its certificate names from the gateway's Config page
# (Edge routers / Trusted peers); the CA can revoke the certificate.
#
# Only EFDI things are touched: every path is checked against a list of system directories first, and nothing shallower than
# three levels (or two, for a name containing "efdi") is ever removed.
set -u

ORIG_ARGS=("$@")
EXECUTE=0; CONFIRM=""; ALL_DOCKER=0; KEEP_NETBIRD=0; NO_SYSTEM=0; NO_DOCKER=0
while [ $# -gt 0 ]; do
    case "$1" in
        --execute) EXECUTE=1 ;;
        --confirm) shift; CONFIRM="${1:-}" ;;
        --all-docker) ALL_DOCKER=1 ;;
        --keep-netbird) KEEP_NETBIRD=1 ;;
        --no-system) NO_SYSTEM=1 ;;
        --no-docker) NO_DOCKER=1 ;;
        -h|--help) sed -n 2,26p "$0"; exit 0 ;;
        *) echo "self-destruct.sh: unknown option $1" >&2; exit 2 ;;
    esac
    shift
done

# Run from a copy outside the repo, so the repo (and this file) can be removed while it runs.
if [ -z "${EFDI_SD_CHILD:-}" ]; then
    ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
    COPY="$(mktemp /tmp/.sd.XXXXXX)" || exit 1
    cp "${BASH_SOURCE[0]}" "$COPY" && chmod 700 "$COPY"
    EFDI_SD_CHILD=1 EFDI_SD_ROOT="$ROOT" exec bash "$COPY" "${ORIG_ARGS[@]}"
fi
ROOT="$EFDI_SD_ROOT"
SELF="$0"
HOST="$(cat /proc/sys/kernel/hostname 2>/dev/null || hostname)"      # BusyBox on RutOS has no hostname command
PATTERN="${EFDI_SD_CONTAINER_PATTERN:-^efdi}"
IMAGE_PATTERN="${EFDI_SD_IMAGE_PATTERN:-^(efdi|compose-)}"
ENV_FILE="$ROOT/compose/.env"
env_get() { if [ -f "$ENV_FILE" ]; then grep -m1 "^$1=" "$ENV_FILE" | cut -d= -f2- | tr -d '[:space:]"'"'"; fi; }

# --- the safety net for paths -------------------------------------------------------------------------------------------------
DENY=(/ /bin /boot /dev /etc /home /lib /lib32 /lib64 /media /mnt /opt /proc /root /run /sbin /srv /sys /tmp /usr /usr/bin /usr/lib
      /usr/local /usr/local/bin /usr/local/mnt /usr/sbin /var /var/lib /var/log /overlay /rom /www /data "${HOME:-/nonexistent}")
deletable() {  # deletable <path>: absolute, no .. segments, not a system directory, deep enough
    local p="$1" real depth d
    [ -n "$p" ] && [ "${p:0:1}" = "/" ] || return 1
    case "/$p/" in */../*) return 1 ;; esac
    real="$(readlink -f -- "$p" 2>/dev/null)" || return 1
    [ -n "$real" ] || return 1
    for d in "${DENY[@]}"; do [ "$real" = "$d" ] && return 1; [ "$p" = "$d" ] && return 1; done
    # this checkout and anything inside it, at any depth: the install folders are /gateway and /edge now (depth 1, no "efdi" in the name)
    if [ -f "$ROOT/compose/docker-compose.yml" ] && { [ "$real" = "$ROOT" ] || [[ "$real" == "$ROOT"/* ]]; }; then return 0; fi
    depth="$(awk -F/ '{print NF-1}' <<<"$real")"
    if [ "$depth" -ge 3 ]; then return 0; fi
    if [ "$depth" -ge 2 ] && [[ "${real,,}" == *efdi* ]]; then return 0; fi
    return 1
}

TARGETS=()
SKIPPED=()
add_target() { local p="${1%/}"; [ -e "$p" ] || return 0; deletable "$p" || { echo "  skipped (not a safe path): $p"; SKIPPED+=("$p"); return 0; }
               local t; for t in "${TARGETS[@]:-}"; do [ "$t" = "$p" ] && return 0; done; TARGETS+=("$p"); }

add_target "$ROOT"
for key in POD_STATE_DIR EFDI_DB_DATA_DIR BUNDLE_DIR; do add_target "$(env_get $key)"; done
[ -n "${BACKUP_DIR:-}" ] && add_target "$BACKUP_DIR"
add_target "$ROOT/compose/state"; add_target "$ROOT/.test-pod-state"
if [ "$NO_SYSTEM" = 0 ]; then
    for p in /var/lib/efdi* /var/lib/efdi-pod /etc/efdi* /opt/efdi* /home/efdi /usr/local/mnt/*/efdi* /usr/local/mnt/*/vpn-bridge \
             /etc/init.d/efdi-* /etc/systemd/system/efdi-*; do add_target "$p"; done
fi

# --- Docker -----------------------------------------------------------------------------------------------------------------------
CONTAINERS=(); IMAGES=(); VOLUMES=(); NETWORKS=()
if [ "$NO_DOCKER" = 0 ] && command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    if [ "$ALL_DOCKER" = 1 ]; then
        mapfile -t CONTAINERS < <(docker ps -aq); mapfile -t IMAGES < <(docker images -aq | sort -u)
        mapfile -t VOLUMES < <(docker volume ls -q); mapfile -t NETWORKS < <(docker network ls --format '{{.Name}}' | grep -v -x -e bridge -e host -e none)
    else
        mapfile -t CONTAINERS < <(docker ps -a --format '{{.Names}}' | grep -E "$PATTERN")
        for c in "${CONTAINERS[@]:-}"; do
            [ -n "$c" ] || continue
            IMAGES+=("$(docker inspect -f '{{.Image}}' "$c" 2>/dev/null)")
            while read -r kind src; do
                case "$kind" in
                    volume) VOLUMES+=("$src") ;;
                    bind) [[ "${src,,}" == *efdi* ]] && add_target "$src" ;;
                esac
            done < <(docker inspect -f '{{range .Mounts}}{{.Type}} {{if eq .Type "volume"}}{{.Name}}{{else}}{{.Source}}{{end}}{{"\n"}}{{end}}' "$c" 2>/dev/null)
        done
        mapfile -t more < <(docker images --format '{{.Repository}} {{.ID}}' | grep -E "$IMAGE_PATTERN" | awk '{print $2}'); IMAGES+=("${more[@]:-}")
        mapfile -t more < <(docker volume ls -q | grep -E "$PATTERN"); VOLUMES+=("${more[@]:-}")
        mapfile -t NETWORKS < <(docker network ls --format '{{.Name}}' | grep -E "$PATTERN")
    fi
fi

# --- NetBird identity -----------------------------------------------------------------------------------------------------------
NB_FILES=()
if [ "$KEEP_NETBIRD" = 0 ] && [ "$NO_SYSTEM" = 0 ]; then
    for f in /etc/netbird/config.json /var/lib/netbird/state.json; do [ -e "$f" ] && NB_FILES+=("$f"); done
fi

# --- report ---------------------------------------------------------------------------------------------------------------------
echo "self-destruct on $HOST — $([ "$EXECUTE" = 1 ] && echo EXECUTE || echo "dry run, nothing is changed")"
echo "directories and files:"; printf '  %s\n' "${TARGETS[@]:-(none)}"
echo "containers: ${CONTAINERS[*]:-(none)}"
echo "images: $(printf '%s\n' "${IMAGES[@]:-}" | sort -u | tr '\n' ' ')"
echo "volumes: ${VOLUMES[*]:-(none)}"; echo "networks: ${NETWORKS[*]:-(none)}"
echo "NetBird identity files: ${NB_FILES[*]:-(none)}"
if [ "$EXECUTE" = 0 ]; then
    echo "Nothing was removed. Run with --execute to wipe."; rm -f -- "$SELF"; exit 0
fi

PHRASE="WIPE $HOST"
if [ -n "$CONFIRM" ]; then
    [ "$CONFIRM" = "$PHRASE" ] || { echo "confirm string is not '$PHRASE': nothing removed" >&2; rm -f -- "$SELF"; exit 3; }
elif [ -t 0 ]; then
    read -r -p "This cannot be undone. Type '$PHRASE' to wipe: " typed
    [ "$typed" = "$PHRASE" ] || { echo "not confirmed: nothing removed"; rm -f -- "$SELF"; exit 3; }
else
    echo "no terminal and no --confirm: nothing removed" >&2; rm -f -- "$SELF"; exit 3
fi

# --- wipe -----------------------------------------------------------------------------------------------------------------------
echo "wiping..."
# 1 stop what runs
[ -x "$ROOT/scripts/stop.sh" ] && "$ROOT/scripts/stop.sh" >/dev/null 2>&1
if [ "$NO_SYSTEM" = 0 ]; then
    for init in /etc/init.d/efdi-*; do [ -x "$init" ] && "$init" stop >/dev/null 2>&1; done
    for unit in /etc/systemd/system/efdi-*.service; do [ -e "$unit" ] && systemctl disable --now "$(basename "$unit")" >/dev/null 2>&1; done
    if [ "${#NB_FILES[@]}" -gt 0 ]; then
        [ -x /etc/init.d/netbird ] && /etc/init.d/netbird stop >/dev/null 2>&1
        command -v systemctl >/dev/null 2>&1 && systemctl stop netbird >/dev/null 2>&1
    fi
fi
# 2 Docker
if [ "${#CONTAINERS[@]}" -gt 0 ]; then docker rm -f "${CONTAINERS[@]}" >/dev/null 2>&1; fi
if [ "${#NETWORKS[@]}" -gt 0 ]; then docker network rm "${NETWORKS[@]}" >/dev/null 2>&1; fi
if [ "${#VOLUMES[@]}" -gt 0 ]; then docker volume rm -f "${VOLUMES[@]}" >/dev/null 2>&1; fi
mapfile -t IMAGES < <(printf '%s\n' "${IMAGES[@]:-}" | sort -u | grep .)
if [ "${#IMAGES[@]}" -gt 0 ]; then docker rmi -f "${IMAGES[@]}" >/dev/null 2>&1; docker rmi -f "${IMAGES[@]}" >/dev/null 2>&1; fi
# 3 files: overwrite the small ones (keys, certificates, configs), then delete everything under each target
zero() { local f="$1" size; size="$(stat -c %s -- "$f" 2>/dev/null)" || return 0
         [ "${size:-0}" -gt 0 ] && dd if=/dev/zero of="$f" bs=4096 count=$(( (size + 4095) / 4096 )) conv=notrunc status=none 2>/dev/null; return 0; }
for t in "${TARGETS[@]:-}" "${NB_FILES[@]:-}"; do
    if [ -z "$t" ] || [ ! -e "$t" ]; then continue; fi
    deletable "$t" || [ "${t#/etc/netbird/}" != "$t" ] || [ "${t#/var/lib/netbird/}" != "$t" ] || continue
    if [ -d "$t" ] && [ ! -L "$t" ]; then
        while IFS= read -r -d '' f; do zero "$f"; done < <(find "$t" -xdev -type f -size -2M -print0 2>/dev/null)
        find "$t" -xdev -mindepth 1 -depth -delete 2>/dev/null
        rmdir -- "$t" 2>/dev/null
    else
        zero "$t"; rm -f -- "$t"
    fi
done
sync
# 4 the note
LINES=("ha, gotcha" "you really thought?" "nice try, fam" "syke")
mkdir -p -- "$ROOT" 2>/dev/null && printf '%s\n' "${LINES[RANDOM % ${#LINES[@]}]}" > "$ROOT/readme.txt"
if [ "${#SKIPPED[@]}" -gt 0 ]; then
    echo "NOT WIPED: these were skipped as unsafe paths and still exist: ${SKIPPED[*]}" >&2; rm -f -- "$SELF"; exit 1
fi
echo "done. $ROOT/readme.txt is all that is left."
rm -f -- "$SELF"
