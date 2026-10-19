#!/bin/sh
# Rebuild the pod image from the repo inside the running pod, replace the container with one on the new image, and remove the
# old image: nothing on the /home/efdi volume (repo, certificates, state, .env) is touched. Plain sh: RutOS has no bash.
#   sh pod-rebuild.sh [image]       run on the router, next to pod-run.sh; needs the pod running, because the build context
#                                   (docker/pod/) is read out of it, so `git pull` in the pod first to get the new Dockerfile
# Order, so that a failure leaves the router running: build under a temporary tag; only then stop the pod (its services stop
# gracefully) and start the new one; if the new one does not come up, the old image is started again; the old image and any
# dangling layers are removed only after the new pod runs. Volumes are never pruned.
set -eu
IMAGE="${1:-efdi-edge-pod:1.9.0}"
NAME="${EFDI_POD_NAME:-efdi-edge}"
CONTEXT_DIR="${EFDI_POD_CONTEXT:-/home/efdi/EFDI-Edge/docker/pod}"
HERE="$(cd "$(dirname "$0")" && pwd)"
TEMP="${IMAGE}-new"

die() { echo "pod-rebuild: $*" >&2; exit 1; }
command -v docker >/dev/null 2>&1 || die "docker not found"
[ -f "$HERE/pod-run.sh" ] || die "pod-run.sh must be in the same directory as this script ($HERE)"
[ "$(docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null || echo false)" = true ] \
    || die "the pod $NAME is not running: the build context is read out of it (or build by hand: docs/05-teltonika-router.md)"
docker exec "$NAME" test -f "$CONTEXT_DIR/Dockerfile" || die "no Dockerfile in $CONTEXT_DIR inside the pod: git pull there first"

old_id="$(docker image inspect -f '{{.Id}}' "$IMAGE" 2>/dev/null || true)"

echo "building $IMAGE from $CONTEXT_DIR in the pod (this takes a few minutes; the pod keeps running)"
docker exec "$NAME" tar -C "$CONTEXT_DIR" -c . | docker build --network host -t "$TEMP" - \
    || { docker rmi "$TEMP" >/dev/null 2>&1 || true; die "the build failed; nothing was changed"; }

new_id="$(docker image inspect -f '{{.Id}}' "$TEMP")"
if [ "$new_id" = "$old_id" ]; then
    docker rmi "$TEMP" >/dev/null 2>&1 || true
    echo "the image did not change: the pod is already on it, nothing to replace"
    exit 0
fi
docker tag "$TEMP" "$IMAGE"
docker rmi "$TEMP" >/dev/null

echo "stopping the pod (its services stop gracefully; the volume is kept)"
docker stop -t 30 "$NAME" >/dev/null 2>&1 || true
if ! sh "$HERE/pod-run.sh" "$IMAGE"; then
    echo "pod-rebuild: the new pod did not start" >&2
    if [ -n "$old_id" ]; then
        echo "pod-rebuild: starting the previous image again" >&2
        sh "$HERE/pod-run.sh" "$old_id" || true
    fi
    exit 1
fi
sleep 5
if [ "$(docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null || echo false)" != true ] \
    || ! docker exec "$NAME" test -d /home/efdi/EFDI-Edge; then
    echo "pod-rebuild: the new pod is not healthy" >&2
    [ -z "$old_id" ] || { echo "pod-rebuild: starting the previous image again" >&2; sh "$HERE/pod-run.sh" "$old_id" || true; }
    exit 1
fi

# The new pod runs: the previous build of this image is now untagged ("dangling"), remove it and nothing else. No volume is touched.
docker image prune -f >/dev/null 2>&1 || true
echo "done: $NAME runs on $(docker image inspect -f '{{.Id}}' "$IMAGE" | cut -c8-19); the old image is removed; the volume is untouched"
docker system df
