#!/usr/bin/env bash
# install-journald-cap.sh: keep the systemd journal small on an edge device (little RAM, flash storage).
#
# Writes one journald drop-in and restarts systemd-journald only when the drop-in changed. Docker and service logs are
# capped elsewhere (docker-compose.yml x-logging, scripts/install-logrotate.sh); this covers the OS journal.
# Settings (environment or compose/.env): EFDI_JOURNAL_MAX (disk, default 64M), EFDI_JOURNAL_RUNTIME_MAX (RAM, default 16M),
# EFDI_JOURNAL_KEEP (default 7day).
#
# Usage: scripts/install-journald-cap.sh            install (or refresh)
#        scripts/install-journald-cap.sh --print    print the drop-in, change nothing
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
DIR="${EFDI_JOURNALD_DIR:-/etc/systemd/journald.conf.d}"
# shellcheck source=scripts/_env.sh
. "$ROOT/scripts/_env.sh"
saved_max="${EFDI_JOURNAL_MAX:-}" saved_rt="${EFDI_JOURNAL_RUNTIME_MAX:-}" saved_keep="${EFDI_JOURNAL_KEEP:-}"
efdi_load_env "$ROOT/compose/.env"
MAX="${saved_max:-${EFDI_JOURNAL_MAX:-64M}}"
RT="${saved_rt:-${EFDI_JOURNAL_RUNTIME_MAX:-16M}}"
KEEP="${saved_keep:-${EFDI_JOURNAL_KEEP:-7day}}"
for v in "$MAX" "$RT"; do [[ "$v" =~ ^[0-9]+[KMG]$ ]] || { echo "install-journald-cap.sh: not a size: $v" >&2; exit 2; }; done
[[ "$KEEP" =~ ^[0-9]+(day|week|month|h)$ ]] || { echo "install-journald-cap.sh: not a duration: $KEEP" >&2; exit 2; }

CONF="# Written by scripts/install-journald-cap.sh (EFDI-Edge): small journal for little RAM and flash.
[Journal]
Compress=yes
SystemMaxUse=$MAX
SystemKeepFree=10%
RuntimeMaxUse=$RT
MaxRetentionSec=$KEEP
MaxFileSec=1day
RateLimitIntervalSec=30s
RateLimitBurst=1000
"
if [ "${1:-}" = --print ]; then printf '%s' "$CONF"; exit 0; fi

FILE="$DIR/60-efdi-edge.conf"
if [ -f "$FILE" ] && [ "$(cat "$FILE")" = "$(printf '%s' "$CONF")" ]; then
    echo "install-journald-cap.sh: journal cap already set ($MAX disk, $RT RAM, $KEEP)"; exit 0
fi
sudo install -d -m 755 "$DIR"
printf '%s' "$CONF" | sudo tee "$FILE" >/dev/null
sudo chmod 644 "$FILE"
[ -n "${EFDI_JOURNALD_NO_RESTART:-}" ] || sudo systemctl restart systemd-journald
echo "install-journald-cap.sh: journal capped at $MAX disk, $RT RAM, kept $KEEP"
