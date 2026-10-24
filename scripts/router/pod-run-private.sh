#!/bin/sh
# Forgejo variant of pod-run.sh: clones and downloads from the private Forgejo instead of GitHub (the GitHub original is kept unchanged).
# Create (or recreate) the EFDI-Edge pod container on a Teltonika RUTC50. Plain sh: RutOS has no bash.
#   sh pod-run-private.sh [image]          default image: efdi-edge-pod:1.9.0 (build or load it first, see docs/05-teltonika-router.md)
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

# NetBird runs on the router itself; the pod only reads its interface, so it needs the host network.
iface="${EFDI_NETBIRD_IFACE:-wt0}"
ip -4 addr show "$iface" 2>/dev/null | grep -q 'inet ' \
    || echo "warning: no NetBird interface '$iface' with an address on this router; install.sh in the pod will refuse to continue" >&2

if docker inspect "$NAME" >/dev/null 2>&1; then
    echo "replacing the existing container $NAME (volume $VOLUME is kept)"
    docker stop -t 30 "$NAME" >/dev/null 2>&1 || true   # SIGTERM first: the entrypoint stops the services gracefully
    docker rm -f "$NAME" >/dev/null
fi
docker run -d --name "$NAME" --network host --restart unless-stopped -v "$VOLUME:/home/efdi" "$IMAGE" >/dev/null
echo "pod $NAME is running ($(docker exec "$NAME" uname -m))"
echo "next: docker exec -it $NAME bash   then: git clone ${EFDI_FORGEJO_BASE:-https://git.example.org/user}/EFDI-Edge.git && cd EFDI-Edge && scripts/install-private.sh"
