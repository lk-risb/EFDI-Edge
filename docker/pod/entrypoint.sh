#!/usr/bin/env bash
# Container entrypoint of the EFDI-Edge pod. There is no systemd here, so this is what brings the router back after a
# restart of the container or of the Teltonika: if the repo is installed on the /home/efdi volume, start it again.
# Until then the container just stays up so you can `docker exec -it <name> bash` and run scripts/install.sh.
set -u
# `docker run <image> <command>` runs that command instead (a shell, a one-off script).
[[ $# -gt 0 ]] && exec "$@"
REPO="${EFDI_EDGE_DIR:-/home/efdi/EFDI-Edge}"

if [[ -f "$REPO/compose/.env" && -x "$REPO/scripts/start.sh" ]]; then
    echo "[pod] installed router found in $REPO — starting it"
    EFDI_NONINTERACTIVE=1 "$REPO/scripts/start.sh" --restore || echo "[pod] start.sh exited $? — the container stays up"
else
    echo "[pod] no installed router in $REPO yet — run: git clone <EFDI-Edge url> $REPO && $REPO/scripts/install.sh"
fi

stop() { [[ -x "$REPO/scripts/stop.sh" ]] && "$REPO/scripts/stop.sh" >/dev/null 2>&1; exit 0; }
trap stop TERM INT
while true; do sleep 3600 & wait $!; done
