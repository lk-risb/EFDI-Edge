#!/bin/sh
# Create (or recreate) the EFDI-Edge pod container on a Teltonika RUTC50. Plain sh: RutOS has no bash.
#   sh pod-run.sh [image]          default image: efdi-edge-pod:1.9.0 (build or load it first, see docs/05-edge-hardware.md)
# Safe to re-run: the container is replaced, the /home/efdi volume (repo, certificates, state) is kept.
set -eu
IMAGE="${1:-efdi-edge-pod:1.9.0}"
NAME="${EFDI_POD_NAME:-efdi-edge}"
VOLUME="${EFDI_POD_VOLUME:-efdi-edge-home}"
MIN_FREE_MB="${EFDI_POD_MIN_FREE_MB:-1024}"

command -v docker >/dev/null 2>&1 || { echo "docker not found" >&2; exit 1; }
docker image inspect "$IMAGE" >/dev/null 2>&1 || { echo "image $IMAGE not found on this router: build or load it first" >&2; exit 1; }

# The router's own flash is small; Docker must keep its data on the eMMC (uci dockerd.globals.data_root).
root="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || true)"
[ -d "$root" ] || root=/
free_mb="$(df -Pm "$root" | awk 'NR == 2 {print $4}')"
case "$free_mb" in ''|*[!0-9]*) echo "could not read the free space of $root" >&2; exit 1 ;; esac
if [ "$free_mb" -lt "$MIN_FREE_MB" ]; then
    echo "only ${free_mb} MiB free under Docker's root $root (need ${MIN_FREE_MB}): move Docker's data directory to the eMMC first" >&2
    exit 1
fi

# Default: the pod shares the host network (NetBird runs on the router itself; the pod only reads its interface).
# EFDI_POD_ISOLATED=1: the pod gets its own bridge and can reach nothing but what scripts/router/isolate-pod.sh allows; only the sensor
# UDP port is published, on the LAN address given in EFDI_POD_UDP_BIND. Its traffic leaves through the router, so NetBird routes it.
ISOLATED="${EFDI_POD_ISOLATED:-0}"
if [ "$ISOLATED" = 1 ]; then
    NET="${EFDI_POD_NET:-efdi-pod-net}"; SUBNET="${EFDI_POD_SUBNET:-172.31.77.0/24}"
    UDP_BIND="${EFDI_POD_UDP_BIND:-}"; UDP_PORTS="${EFDI_POD_UDP_PORT:-50000}"      # comma-separated: the same ports as in the installer
    [ -n "$UDP_BIND" ] || { echo "isolated mode needs EFDI_POD_UDP_BIND (the router's LAN address the sensors send to)" >&2; exit 1; }
    docker network inspect "$NET" >/dev/null 2>&1 || docker network create --subnet "$SUBNET" "$NET" >/dev/null
    NETWORK_ARGS="--network $NET -e EFDI_NETWORK_ISOLATED=1"
    for port in $(echo "$UDP_PORTS" | tr ',' ' '); do NETWORK_ARGS="$NETWORK_ARGS -p $UDP_BIND:$port:$port/udp"; done
else
    iface="${EFDI_NETBIRD_IFACE:-wt0}"
    ip -4 addr show "$iface" 2>/dev/null | grep -q 'inet ' \
        || echo "warning: no NetBird interface '$iface' with an address on this router; install.sh in the pod will refuse to continue" >&2
    NETWORK_ARGS="--network host"
fi

if docker inspect "$NAME" >/dev/null 2>&1; then
    echo "replacing the existing container $NAME (volume $VOLUME is kept)"
    docker stop -t 30 "$NAME" >/dev/null 2>&1 || true   # SIGTERM first: the entrypoint stops the services gracefully
    docker rm -f "$NAME" >/dev/null
fi
# shellcheck disable=SC2086
docker run -d --name "$NAME" $NETWORK_ARGS --restart unless-stopped -v "$VOLUME:/home/efdi" "$IMAGE" >/dev/null
[ "$ISOLATED" = 1 ] && echo "isolated: now run  sh isolate-pod.sh --gateway-ip <gateway NetBird address> [--quic] [--ca IP] [--dns IP] --execute  as root"
echo "pod $NAME is running ($(docker exec "$NAME" uname -m))"
# Where to clone from: EFDI_REPO_URL, else where this checkout came from (without a login in the address).
url="${EFDI_REPO_URL:-$(git -C "$(dirname "$0")" remote get-url origin 2>/dev/null | sed 's#//[^/@]*@#//#')}"
echo "next: docker exec -it $NAME bash   then: git clone ${url:-https://github.com/lk-risb/EFDI-Edge.git} EFDI-Edge && cd EFDI-Edge && scripts/install.sh"
