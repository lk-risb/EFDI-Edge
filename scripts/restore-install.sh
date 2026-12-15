#!/usr/bin/env bash
# Go back to how the router was before an install.sh run. install.sh copies compose/.env, the Zenoh config and TLS files, and the
# certificates to ${POD_STATE_DIR}/backups/install-<time>/ before it changes anything; this puts one of those copies back.
#
#   scripts/restore-install.sh               list the backups
#   scripts/restore-install.sh <backup-dir>  stop the services, restore the files, start them again
#
# Only files that were in the backup are written back; nothing else is deleted. Take a backup of the current state first if in doubt:
# the restore itself copies what it replaces to <backup-dir>/replaced-<time>/.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"   # -P: the real folder, also when called through a symlink
ENV_FILE="$ROOT/compose/.env"
POD_STATE_DIR="${POD_STATE_DIR:-$(grep '^POD_STATE_DIR=' "$ENV_FILE" 2>/dev/null | head -1 | cut -d= -f2- | tr -d '[:space:]')}"
[[ -n "$POD_STATE_DIR" ]] || { echo "POD_STATE_DIR is not set and compose/.env does not give it: nothing to restore from" >&2; exit 1; }
BACKUPS="$POD_STATE_DIR/backups"

if [[ $# -eq 0 ]]; then
    echo "backups in $BACKUPS:"
    ls -1d "$BACKUPS"/install-* 2>/dev/null || echo "  (none)"
    echo "restore one with: $0 <backup-dir>"
    exit 0
fi
SRC="$(cd "$1" && pwd)"
[[ "$SRC" == "$BACKUPS"/install-* ]] || { echo "$SRC is not one of the backups under $BACKUPS" >&2; exit 2; }

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
SAFE="$SRC/replaced-$STAMP"
umask 077
mkdir -p "$SAFE"
"$ROOT/scripts/stop.sh" native >/dev/null 2>&1 || true

restore() {   # restore <path inside the backup> <live path>
    local from="$SRC/$1" to="$2"
    [[ -e "$from" ]] || return 0
    if [[ -e "$to" ]]; then mkdir -p "$SAFE/$(dirname "$1")"; cp -a "$to" "$SAFE/$1"; fi
    mkdir -p "$(dirname "$to")"
    cp -a "$from" "$to"
    echo "restored $to"
}
restore compose.env "$ENV_FILE"
restore zenoh/config.json5 "$POD_STATE_DIR/zenoh/config.json5"
for f in "$SRC"/zenoh/tls/*; do [[ -e "$f" ]] && restore "zenoh/tls/$(basename "$f")" "$POD_STATE_DIR/zenoh/tls/$(basename "$f")"; done
for f in "$SRC"/certs/efdi/*; do [[ -e "$f" ]] && restore "certs/efdi/$(basename "$f")" "$POD_STATE_DIR/certs/efdi/$(basename "$f")"; done

echo "starting the services again"
EFDI_NONINTERACTIVE=1 "$ROOT/scripts/start.sh" --restore
