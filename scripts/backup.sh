#!/usr/bin/env bash
# backup.sh — one encrypted, timestamped archive of everything a pod cannot rebuild, and the way back from it.
# The same file is in EFDI (gateway) and EFDI-Edge (edge router); keep them identical.
#
#   scripts/backup.sh                      make a backup (same as "create")
#   scripts/backup.sh list                 list the backups in the backup directory
#   scripts/backup.sh restore <archive>    put an archive back (stops the native services, asks first)
#
# What goes in: compose/.env, the router CA / policy signer / step-ca (pki), the Zenoh config and TLS files, the admin settings and
# integrations (not the radar sites file), the certificates, and a pg_dump of the admin database when the pod has one. What stays out: the Zenoh storage
# (rocksdb), the live Postgres data directory (the dump replaces it), logs, stats and build caches: they can be rebuilt.
#
# The archive holds private keys, so it is encrypted (AES-256, PBKDF2) with a passphrase that this script takes only from a hidden
# prompt or from a file (BACKUP_PASSPHRASE_FILE, mode 600); it is never read from the environment or the command line. Lose the
# passphrase and the archive is useless, so keep it somewhere other than this machine.
#
#   BACKUP_DIR              where archives are written (default ${POD_STATE_DIR}/backups/app: the same disk as the pod, so copy
#                           them off the machine too: the Proxmox "backup" storage or another host)
#   BACKUP_KEEP             how many archives to keep in BACKUP_DIR (default 14; older ones of this script are deleted)
#   BACKUP_SCP              also copy each new archive to this place with scp, e.g. backup@host:/srv/efdi-backups/ (the archive is
#                           already encrypted). Key login only, no password prompt; the host key must already be in known_hosts
#                           (ssh to it once by hand), it is never accepted automatically. BACKUP_SCP_KEY names the key file.
#                           Old archives on that host are not deleted. A failed copy fails the run but keeps the local archive.
#   BACKUP_PASSPHRASE_FILE  file holding the passphrase, for unattended runs (cron)
#   BACKUP_YES=1            restore without the confirmation question
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"   # -P: the real folder, also when called through a symlink
ENV_FILE="$ROOT/compose/.env"
COMPOSE_FILE="$ROOT/compose/docker-compose.yml"
DB_CONTAINER="efdi-pod-zenoh-admin-db"
# Paths under POD_STATE_DIR that are worth keeping; any that does not exist on this pod is skipped.
ITEMS=(pki zenoh zenoh-test zenoh-admin zenoh-admin-data integrations certs)
# integrations/radar/sites.json is where the radars stand (radar_privacy.py): it stays out of every archive and every replaced-* copy; the CAT-34
# translator writes it again from the radar's next status report. visibility.json (which radars the operator showed) is kept.
RADAR_SITES="integrations/radar/sites.json"
EXCLUDES=(state/zenoh/rocksdb state/zenoh-test/rocksdb state/zenoh-admin/postgres "state/$RADAR_SITES")

die() { echo "backup.sh: $*" >&2; exit 1; }
env_get() { if [ -f "$ENV_FILE" ]; then grep -m1 "^$1=" "$ENV_FILE" | cut -d= -f2- | tr -d '[:space:]' || true; fi; }

POD_STATE_DIR="${POD_STATE_DIR:-$(env_get POD_STATE_DIR)}"
[ -n "$POD_STATE_DIR" ] || [ "${1:-}" = restore ] || die "POD_STATE_DIR is not set and $ENV_FILE does not give it"
BACKUP_DIR="${BACKUP_DIR:-$POD_STATE_DIR/backups/app}"
BACKUP_KEEP="${BACKUP_KEEP:-14}"
DB_USER="$(env_get ZENOH_ADMIN_DB_USER)"
DB_PORT="$(env_get ZENOH_ADMIN_DB_PORT)"; DB_PORT="${DB_PORT:-5433}"
umask 077

STAGE=""
# The passphrase goes to openssl through a file descriptor, so it never appears in a process list.
PASS=""
get_pass() {  # get_pass confirm|once
    if [ -n "${BACKUP_PASSPHRASE_FILE:-}" ]; then
        [ -r "$BACKUP_PASSPHRASE_FILE" ] || die "cannot read $BACKUP_PASSPHRASE_FILE"
        IFS= read -r PASS < "$BACKUP_PASSPHRASE_FILE" || true
    else
        [ -t 0 ] || die "no terminal for the passphrase prompt: set BACKUP_PASSPHRASE_FILE"
        read -rsp "  Backup passphrase: " PASS; echo
        if [ "$1" = confirm ]; then
            local again; read -rsp "  Again: " again; echo
            [ "$PASS" = "$again" ] || die "the two passphrases differ"
        fi
    fi
    [ "${#PASS}" -ge 12 ] || die "the passphrase must be at least 12 characters"
}
encrypt() { openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt -pass fd:3 3< <(printf '%s' "$PASS"); }
decrypt() { openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass fd:3 3< <(printf '%s' "$PASS"); }

db_running() { [ -n "$DB_USER" ] && [ -n "$(docker ps -q -f "name=^${DB_CONTAINER}$" 2>/dev/null)" ]; }

create() {
    mkdir -p "$BACKUP_DIR"
    get_pass confirm
    local stamp out stage
    stage="$(mktemp -d "$BACKUP_DIR/.stage.XXXXXX")"; STAGE="$stage"
    trap '[ -z "$STAGE" ] || rm -r "$STAGE"' EXIT
    stamp="$(date -u +%Y%m%dT%H%M%SZ)"
    mkdir -p "$stage/state"
    for item in "${ITEMS[@]}"; do
        [ -e "$POD_STATE_DIR/$item" ] && ln -s "$POD_STATE_DIR/$item" "$stage/state/$item"
    done
    [ -f "$ENV_FILE" ] && cp "$ENV_FILE" "$stage/compose.env"
    if [ -n "$DB_USER" ]; then
        db_running || die "the pod has an admin database ($DB_USER) but $DB_CONTAINER is not running: start it, or the backup would silently lack the database"
        docker exec "$DB_CONTAINER" pg_dump -p "$DB_PORT" -U "$DB_USER" --clean --if-exists admin > "$stage/db.sql"
        [ -s "$stage/db.sql" ] || die "pg_dump wrote nothing"
    fi
    printf 'created=%s\nhost=%s\nroot=%s\ndb=%s\n' "$stamp" "$(hostname)" "$ROOT" "$([ -s "$stage/db.sql" ] && echo yes || echo no)" > "$stage/INFO"
    out="$BACKUP_DIR/efdi-backup-$(hostname)-$stamp.tar.gz.enc"
    local excl=(); for e in "${EXCLUDES[@]}"; do excl+=(--exclude="$e"); done
    tar -czhf - -C "$stage" "${excl[@]}" . | encrypt > "$out.partial"
    mv "$out.partial" "$out"
    # Confirm the archive can be opened and read before calling it a backup.
    decrypt < "$out" | tar -tzf - >/dev/null || { mv "$out" "$out.BAD"; die "the new archive does not read back: kept as $out.BAD"; }
    find "$BACKUP_DIR" -maxdepth 1 -name 'efdi-backup-*.tar.gz.enc' | sort -r | tail -n +"$((BACKUP_KEEP + 1))" | while IFS= read -r old; do rm "$old"; done
    if [ -n "${BACKUP_SCP:-}" ]; then
        scp -q -o BatchMode=yes ${BACKUP_SCP_KEY:+-i "$BACKUP_SCP_KEY"} "$out" "$BACKUP_SCP" \
            || die "the archive is saved locally as $out but the copy to $BACKUP_SCP failed (key login, known_hosts and the remote path?)"
        echo "Copied to $BACKUP_SCP"
    fi
    echo "Backup written: $out ($(du -h "$out" | cut -f1))"
    case "$BACKUP_DIR/" in "$POD_STATE_DIR"/*) echo "  It is on the same disk as the pod: copy it to another machine or the Proxmox backup storage." ;; esac
}

list() { ls -lh "$BACKUP_DIR"/efdi-backup-*.tar.gz.enc 2>/dev/null || echo "no backups in $BACKUP_DIR"; }

restore() {
    local archive="${1:-}" stamp saved stage
    [ -f "$archive" ] || die "usage: backup.sh restore <archive>"
    get_pass once
    stage="$(mktemp -d)"; STAGE="$stage"
    trap '[ -z "$STAGE" ] || rm -r "$STAGE"' EXIT
    decrypt < "$archive" | tar -xzpf - -C "$stage" || die "cannot open the archive: wrong passphrase or damaged file"
    [ -f "$stage/INFO" ] || die "$archive is not a backup made by this script"
    if [ -z "$POD_STATE_DIR" ]; then      # a new machine: nothing is installed here, so the state goes where it was on the old one
        [ -f "$stage/compose.env" ] || die "POD_STATE_DIR is not set, and neither $ENV_FILE nor the archive gives it"
        POD_STATE_DIR="$(ENV_FILE="$stage/compose.env" env_get POD_STATE_DIR)"
        [ -n "$POD_STATE_DIR" ] || die "POD_STATE_DIR is not set, and the archive does not give it"
    fi
    echo "Archive: $archive"; sed 's/^/  /' "$stage/INFO"
    if [ "${BACKUP_YES:-0}" != 1 ]; then
        echo "This overwrites files in $POD_STATE_DIR and compose/.env$([ -f "$stage/db.sql" ] && echo ' and replaces the admin database') with the archive's copies."
        local ans; read -rp "  Type 'restore' to go on: " ans; [ "$ans" = restore ] || die "not confirmed"
    fi
    stamp="$(date -u +%Y%m%dT%H%M%SZ)"
    saved="$POD_STATE_DIR/backups/replaced-$stamp"
    mkdir -p "$saved"
    "$ROOT/scripts/stop.sh" native >/dev/null 2>&1 || true
    if [ -e "$POD_STATE_DIR/lock" ]; then exec 8<>"$POD_STATE_DIR/lock"; flock 8; fi      # a T2: its timer writes the same files
    if [ -d "$stage/state" ]; then
        for item in "$stage"/state/*; do
            name="$(basename "$item")"
            if [ -e "$POD_STATE_DIR/$name" ]; then cp -a "$POD_STATE_DIR/$name" "$saved/"; fi
        done
        cp -a "$stage/state/." "$POD_STATE_DIR/"
        rm -f "$saved/$RADAR_SITES"     # the live file was not touched; no second copy of the radar sites
    fi
    if [ -f "$stage/compose.env" ]; then
        [ -f "$ENV_FILE" ] && cp -a "$ENV_FILE" "$saved/compose.env"
        cp "$stage/compose.env" "$ENV_FILE"
    fi
    if [ -f "$stage/db.sql" ]; then
        db_running || die "the files are restored, the database is not yet: $DB_CONTAINER does not run. Start the pod (on a new machine: scripts/install.sh), then run this restore again"
        docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" stop zenoh-admin >/dev/null 2>&1 || true
        docker exec -i "$DB_CONTAINER" psql -p "$DB_PORT" -U "$DB_USER" -v ON_ERROR_STOP=1 -q admin < "$stage/db.sql" >/dev/null
    fi
    echo "Restored. What was replaced is in $saved. Start the pod again: scripts/start.sh (on a new machine: scripts/install.sh)"
}

case "${1:-create}" in
    create) create ;;
    list) list ;;
    restore) restore "${2:-}" ;;
    *) die "usage: backup.sh [create|list|restore <archive>]" ;;
esac
