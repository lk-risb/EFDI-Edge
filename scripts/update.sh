#!/usr/bin/env bash
# Fast-forward update with automatic recovery.
#
#   update.sh                 move to the tip of this branch's upstream (shows the changes and asks first when run from a terminal)
#   update.sh --to <tag>      move to a release tag (for example v0.9.0, or stable); checked with git verify-tag against a signers file
#                             (EFDI_ALLOWED_SIGNERS, $POD_STATE_DIR/allowed_signers or $POD_STATE_DIR/zenoh/allowed_signers); refused without one
#   update.sh --rollback      go back to the version this checkout was on before the last update
#   --os                      also patch the host OS (apt upgrade) AFTER the code update; a failure there only warns
#   --os-only                 patch the host OS and nothing else (no fetch); the fleet command os_update runs this
#   --yes (or EFDI_UPDATE_YES=1) skips the question
#   --force                   rebuild and restart even when nothing changed since the last completed update
# The OS has its own track (unattended security upgrades, fleet os_update); by default this script moves the code only.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"   # -P: the real folder, also when called through a symlink
ENV_FILE="$ROOT/compose/.env"
COMPOSE_FILE="$ROOT/compose/docker-compose.yml"
PYTHON="$ROOT/compose/venv/bin/python3"

ORIG_ARGS=("$@")          # kept for the restart below, when update.sh itself changed
TARGET_TAG="" ROLLBACK=0 ASSUME_YES="${EFDI_UPDATE_YES:-0}" OS_PATCH=0 OS_ONLY=0 FORCE=0
while [ $# -gt 0 ]; do
    case "$1" in
        --to) [ $# -ge 2 ] || { echo "update.sh: --to needs a tag" >&2; exit 2; }; TARGET_TAG="$2"; shift 2 ;;
        --rollback) ROLLBACK=1; shift ;;
        --yes|-y) ASSUME_YES=1; shift ;;
        --os) OS_PATCH=1; shift ;;
        --os-only) OS_ONLY=1; shift ;;
        --force) FORCE=1; shift ;;
        *) echo "usage: update.sh [--to <tag> | --rollback] [--yes] [--os | --os-only] [--force]" >&2; exit 2 ;;
    esac
done
[ -z "$TARGET_TAG" ] || [ "$ROLLBACK" = 0 ] || { echo "update.sh: use --to or --rollback, not both" >&2; exit 2; }

# shellcheck source=scripts/_spinner.sh
. "$ROOT/scripts/_spinner.sh"
# shellcheck source=scripts/_release.sh
. "$ROOT/scripts/_release.sh"
# shellcheck source=scripts/_os.sh
. "$ROOT/scripts/_os.sh"
# shellcheck source=scripts/_deps.sh
. "$ROOT/scripts/_deps.sh"
# shellcheck source=scripts/cleanup_stale_pycache.sh
. "$ROOT/scripts/cleanup_stale_pycache.sh"

# ── OS facts first, in the RutOS login-banner layout ─────────────────────
# shellcheck source=scripts/_banner.sh
[[ -f "$ROOT/scripts/_banner.sh" ]] && { . "$ROOT/scripts/_banner.sh"; os_banner; }

# ── Startup banner ──────
echo -e "${C}"
cat <<'BANNER'
=================================================
 _____ _____ ____ ___   _____ ____   ____ _____
| ____|  ___|  _ \_ _| | ____|  _ \ / ___| ____|
|  _| | |_  | | | | |  |  _| | | | | |  _|  _|
| |___|  _| | |_| | |  | |___| |_| | |_| | |___
|_____|_|   |____/___| |_____|____/ \____|_____|
=================================================
BANNER
echo -e "${NC}"

banner "Update"

# Numbered, framed step banners (
# "====\n[N/TOTAL] Title...\n====" style), overriding _spinner.sh's plain
# underlined section() for this script only.
TOTAL_STEPS=$(( $(grep -c '^section "' "${BASH_SOURCE[0]}") + OS_PATCH ))
STEP=0
SECTION_TITLE=""
_SECTION_RULE="$(printf '=%.0s' $(seq 1 70))"
section() {
    STEP=$((STEP + 1))
    SECTION_TITLE="$*"
    echo -e "\n${C}${_SECTION_RULE}${NC}"
    echo -e "${C}[$STEP/$TOTAL_STEPS] ${SECTION_TITLE}...${NC}"
    echo -e "${C}${_SECTION_RULE}${NC}\n"
}
section_done() { ok "[$STEP/$TOTAL_STEPS] ${SECTION_TITLE} COMPLETED."; }

section "Preflight checks"
[ -f "$ENV_FILE" ] || fail "compose/.env not found — run ./install.sh first"
# A router that scripts/edge.py installed has other processes than this script knows, and moves to signed releases only.
! grep -qx 'EDGE_INSTALLED_BY=edge.py' "$ENV_FILE" || exec "$PYTHON" "$ROOT/scripts/edge.py" update "${ORIG_ARGS[@]}"
[ -d "$ROOT/.git" ] || fail "Not a git repo — clone via git, not a manual download"
cd "$ROOT"
POD_STATE_DIR="${POD_STATE_DIR:-$(grep '^POD_STATE_DIR=' "$ENV_FILE" 2>/dev/null | head -1 | cut -d= -f2- | tr -d '[:space:]')}"
export POD_STATE_DIR
# shellcheck source=scripts/_zenoh.sh
. "$ROOT/scripts/_zenoh.sh"

# Same check as reinstall.sh: if install.sh never finished, the Zenoh router
# config doesn't exist yet — `docker compose up` doesn't error on a missing
# bind-mount source, Docker silently creates an empty directory there
# instead, and zenohd then crashes with a confusing "Is a directory" instead
# of the real problem. Catch it here with an actionable message.
POD_STATE_DIR="$(grep '^POD_STATE_DIR=' "$ENV_FILE" | head -1 | cut -d= -f2- | tr -d '[:space:]')"
ZENOH_CONFIG="${POD_STATE_DIR}/zenoh/config.json5"
if [ -d "$ZENOH_CONFIG" ]; then
    rmdir "$ZENOH_CONFIG" 2>/dev/null || true
fi
[ -f "$ZENOH_CONFIG" ] || fail "Zenoh config not found at $ZENOH_CONFIG — this router was never fully installed. Run ./install.sh first."
# The router runs as uid/gid 10001 since the efdi-zenoh-router 1.10.2-pq image (upstream's ran as root): its config and TLS files
# must be group-readable by 10001. Group only: private keys stay closed to everyone else.
for _p in "$POD_STATE_DIR/zenoh/tls" "$ZENOH_CONFIG"; do
    [ -e "$_p" ] || continue
    find "$_p" -xdev -type d -exec chgrp 10001 {} + -exec chmod g+rx {} + 2>/dev/null || true
    find "$_p" -xdev -type f -exec chgrp 10001 {} + -exec chmod g+r {} + 2>/dev/null || true
done
section_done

# Host OS packages — separate from the pinned container/Python dependency
# versions below. Only apt-based hosts are supported (Debian is this
# project's actual target); anything else is skipped with a warning rather
# than failing the whole update over it.
if [ "$OS_ONLY" = 1 ]; then
    section "Host OS patching"
    os_patch || true
    section_done
    exit 0
fi

section "Pulling latest changes"
branch="$(release_branch)" || fail "Cannot tell which branch to follow (see above)"
upstream="$(git rev-parse --abbrev-ref "${branch}@{upstream}" 2>/dev/null)" \
    || fail "Branch '$branch' has no upstream configured"
old_head="$(git rev-parse HEAD)"

# This router's checkout is a deployment target, not a place for hand-edited
# tracked files — the only intended local state is .env / PID / state dirs
# (all untracked). But live troubleshooting sometimes leaves a tracked file
# hand-patched here (e.g. over SSH) ahead of the matching commit landing
# upstream, and previously that made this fast-forward hard-fail with a
# manual-intervention wall of text every single time, on every subsequent
# ./update.sh run, until someone ran `git checkout -- <files>` by hand.
# Stash any tracked modifications out of the way first so the pull always
# goes through; the stash is discarded (not restored) afterward, since a
# hand-patch on this router is superseded, by definition, the moment the
# real commit is pulled — this router is never the place such a change
# should live.
autostash=0
if [ -n "$(git status --porcelain --untracked-files=no --ignore-submodules=all)" ]; then
    warn "Tracked files were locally modified on this router — stashing them so the pull can proceed (they will be discarded, not restored, since this router's checkout should always match the repo):"
    git status --porcelain --untracked-files=no --ignore-submodules=all
    git stash push -q -m "update.sh-autostash-$(date +%s)"
    autostash=1
fi

# The gateway's resolver (NetBird's) drops a lookup now and then (docs: troubleshooting, DNS); give the remote's name a few
# chances to resolve before git is blamed. Never fails by itself: git reports a name that really does not resolve.
_remote_host="$(git remote get-url origin 2>/dev/null | sed -nE 's#^[a-z+]+://([^@/]*@)?([^/:]+).*#\2#p')"
if [[ -n "$_remote_host" ]]; then
    for _try in 1 2 3 4 5; do
        getent hosts "$_remote_host" >/dev/null 2>&1 && break
        sleep 3
    done
fi

# A private remote asks for a username and a password (or token). Ask before the spinner starts so the prompt is visible, and keep the
# answer in memory only (git credential-cache, wiped when this script ends): nothing is written to disk, even when the host has a credential
# helper such as `store` configured (the empty helper below resets it). Without a terminal, never prompt.
_git_cred=(-c "credential.helper=" -c "credential.helper=cache --timeout=300")
STOPPED=0   # 1 while the router and the services are down: whatever ends the script then, they are started again
_update_exit() {
    local rc=$?
    git credential-cache exit >/dev/null 2>&1 || true
    [ "$STOPPED" = 0 ] || restore_previous
    [ -z "${_wheels:-}" ] || rm -r "$_wheels"
    return "$rc"
}
trap _update_exit EXIT
if [ "$ROLLBACK" = 0 ] && [ -t 0 ] && [ -t 1 ]; then
    _ls_err="$(mktemp)"
    if ! git "${_git_cred[@]}" ls-remote origin >/dev/null 2>"$_ls_err"; then
        cat "$_ls_err" >&2
        if grep -qE 'returned error: 5[0-9][0-9]' "$_ls_err"; then
            _code="$(grep -oE 'returned error: 5[0-9][0-9]' "$_ls_err" | head -1 | grep -oE '5[0-9][0-9]')"
            rm -f "$_ls_err"
            fail "The git server answered HTTP ${_code}: the server or its proxy is down or restarting. Your username and token are not the problem; try again in a few minutes, or check the Forgejo host."
        elif grep -qE 'returned error: 40[13]|Authentication failed' "$_ls_err"; then
            rm -f "$_ls_err"
            fail "The git server refused the username or token (docs: Updating from a private repository)"
        fi
        rm -f "$_ls_err"
        fail "Could not reach the git remote (no network, DNS, or a wrong address); see the git message above (docs: Updating from a private repository)"
    fi
    rm -f "$_ls_err"
else
    export GIT_TERMINAL_PROMPT=0
    # No terminal (the gateway started this): git asks compose/control/fetch_deploy_credentials.py, which fetches the Forgejo read credential from the
    # gateway with this router's own certificate and keeps it nowhere. A router the gateway no longer lists gets nothing and the fetch fails with an
    # authentication message instead of waiting for a password nobody can type.
    _envval() { sed -n "s/^$1=//p" "$ENV_FILE" 2>/dev/null | head -1 | tr -d '[:space:]'; }   # sed: a missing line is empty, not an error
    GATEWAY_WEBUI_URL="${GATEWAY_WEBUI_URL:-$(_envval GATEWAY_WEBUI_URL)}"
    PARTNER_NAMESPACE="${PARTNER_NAMESPACE:-$(_envval PARTNER_NAMESPACE)}"
    EFDI_CERT_DIR="${EFDI_CERT_DIR:-$(_envval EFDI_CERT_DIR)}"
    [ -n "$EFDI_CERT_DIR" ] || EFDI_CERT_DIR="$(_envval BUNDLE_DIR)/efdi"
    if [ -n "$GATEWAY_WEBUI_URL" ]; then
        export GATEWAY_WEBUI_URL PARTNER_NAMESPACE EFDI_CERT_DIR
        _git_cred=(-c "credential.helper=" -c "credential.helper=!$PYTHON $ROOT/compose/control/fetch_deploy_credentials.py")
    fi
fi

pull_log="$(mktemp)"
spin_start "Fetching latest changes ($upstream)"
# The way back needs no server: the version before is in this checkout.
if [ "$ROLLBACK" = 0 ] && ! git "${_git_cred[@]}" fetch --prune --tags --force >"$pull_log" 2>&1; then
    spin_stop ""
    cat "$pull_log"
    rm -f "$pull_log"
    fail "git fetch failed — an authentication or 'repository not found' message above means the username or token was refused (docs: Updating from a private repository); otherwise check network and the remote"
fi
_signers="${EFDI_ALLOWED_SIGNERS:-}"
[ -n "$_signers" ] || { [ -r "${POD_STATE_DIR}/allowed_signers" ] && _signers="${POD_STATE_DIR}/allowed_signers"; } || true
# The gateway's console writes the signers it was given next to the router config; an edge gets its own copy from the fleet intent.
[ -n "$_signers" ] || { [ -r "${POD_STATE_DIR}/zenoh/allowed_signers" ] && _signers="${POD_STATE_DIR}/zenoh/allowed_signers"; } || true
_previous_file="${POD_STATE_DIR}/previous-version"
if ! target="$(release_target "$upstream" "$TARGET_TAG" "$ROLLBACK" "$_previous_file" "$_signers" 2>>"$pull_log")"; then
    spin_stop ""
    cat "$pull_log"
    rm -f "$pull_log"
    fail "Cannot choose the version to move to (see above)"
fi
if [ "$target" != "$old_head" ]; then
    spin_stop "Now at $(release_describe); moving to $(git describe --tags --always "$target")"
    git --no-pager log --oneline --max-count=25 "$old_head..$target" 2>/dev/null || true
    if git merge-base --is-ancestor "$target" "$old_head"; then warn "This moves BACK to an older version"; fi
    if [ "$ASSUME_YES" != 1 ] && [ -t 0 ] && [ -t 1 ]; then
        read -rp "  Proceed? [Y/n]: " _go
        if ! [[ "${_go:-Y}" =~ ^[Yy] ]]; then
            [ "$autostash" = "1" ] && git stash pop -q
            rm -f "$pull_log"
            fail "Cancelled; nothing was changed"
        fi
    fi
    spin_start "Moving to $(git describe --tags --always "$target")"
fi
if ! release_apply "$target" >>"$pull_log" 2>&1; then
    spin_stop ""
    cat "$pull_log"
    rm -f "$pull_log"
    fail "Could not move to the chosen version (see above)"
fi
# Not on a rollback: this script starts itself again after the move, and the version just left would then be the next target, for ever.
[ "$ROLLBACK" = 1 ] || [ "$old_head" = "$(git rev-parse HEAD)" ] || release_remember "$old_head" "$_previous_file"
rm -f "$pull_log"
if [ "$autostash" = "1" ]; then
    warn "Discarding the stashed local modifications (superseded by the pull above)"
    git stash drop -q
fi
spin_stop "Up to date: $(git log -1 --format='%h %s')"

if [ "$old_head" != "$(git rev-parse HEAD)" ]; then
    git --no-pager diff --stat "$old_head" HEAD
    cleanup_stale_pycache "$old_head" HEAD
    cleanup_stale_service_state "$old_head" HEAD "$POD_STATE_DIR"
    if ! git diff --quiet "$old_head" HEAD -- docker/pod; then
        warn "docker/pod/ changed: the pod image is built outside the pod, so this update cannot apply it. On the router's shell run: sh pod-rebuild.sh (docs/05-edge-hardware.md, 'Rebuilding the image later')"
    fi
    # This script AND every file it sources are already loaded in the old version; a change to any of them restarts it. (The old check named `update.sh`,
    # a path that does not exist at the repository root, so it never fired.)
    # shellcheck disable=SC2016  # the single quotes are a sed program, not a shell expansion
    mapfile -t _self_files < <({ echo scripts/update.sh; sed -n 's|^\. "\$ROOT/\(scripts/[A-Za-z0-9_]*\.sh\)".*|\1|p' "$ROOT/scripts/update.sh"; })
    if ! git diff --quiet "$old_head" HEAD -- "${_self_files[@]}"; then
        info "update.sh or a script it loads changed — restarting from the updated version"
        exec bash "$ROOT/scripts/update.sh" "${ORIG_ARGS[@]}"
    fi
else
    dim "No changes — already up to date."
fi
section_done

# Nothing new since the last update that COMPLETED: stop here (no shutdown, rebuild or restart). The marker is written only at the very end, so an
# update that was interrupted after the pull is finished by the next run instead of being skipped. --force rebuilds anyway.
_deployed_file="${POD_STATE_DIR}/deployed-commit"
if [ "$FORCE" = 0 ] && [ -f "$_deployed_file" ] && [ "$(cat "$_deployed_file")" = "$(git rev-parse HEAD)" ]; then
    if [ "$OS_PATCH" = 1 ]; then
        section "Host OS patching"
        os_patch || true
        section_done
    fi
    ok "Nothing to update: services left running on $(git log -1 --format='%h %s') (--force rebuilds anyway)"
    exit 0
fi

# After the pull on purpose: when this script itself changed it has been restarted from the new version by now, so a new step runs on the same update.
section "System packages"
# Only what is MISSING is installed (one list in _os.sh); nothing is upgraded here. OS patching is --os / --os-only.
os_ensure_packages
# A host installed before the OS track existed gets the unattended security upgrades once (EFDI_OS_AUTO_SECURITY=0 leaves it alone).
[ "${EFDI_OS_AUTO_SECURITY:-1}" != 1 ] || [ -f /etc/apt/apt.conf.d/52efdi-unattended ] || os_auto_security || true
# The unit of an edge installed before v0.2.1 waits in a circle at boot, and systemd then leaves out any service, Docker too.
# firewall.py writes the unit anew; --add without a port keeps every rule.
firewall_unit() {
    local unit="${EFDI_FIREWALL_UNIT:-/etc/systemd/system/efdi-firewall.service}"
    if [ ! -f "$unit" ] || grep -q '^DefaultDependencies=no' "$unit"; then return 0; fi
    if sudo -n python3 -I "$ROOT/scripts/firewall.py" --add; then
        ok "Firewall: its unit starts before the network without a circle now"
    else
        warn "The firewall unit is an old one, and Docker can stay off after a restart. By hand: sudo python3 $ROOT/scripts/firewall.py --add"
    fi
}
firewall_unit
section_done

section "Environment backfill"
chmod 600 "$ENV_FILE"
# Settings of the HTTP control agent that routers had until 22 December 2026, two of them secrets: taken out of an old compose/.env. Same line in install.sh.
RETIRED_KEYS="EFDI_CONTROL_BIND|EFDI_CONTROL_PORT|EFDI_CONTROL_URL|EFDI_CONTROL_TOKEN|EFDI_SHELL_CONTROL_HOST|EFDI_SHELL_CONTROL_PORT|ZENOH_ADMIN_SECRET_KEY"
sed -i -E "/^(${RETIRED_KEYS})=/d" "$ENV_FILE"
backfill() {
    local key="$1" value="$2"
    if ! grep -q "^${key}=." "$ENV_FILE"; then
        sed -i "/^${key}=/d" "$ENV_FILE"
        printf '%s=%s\n' "$key" "$value" >>"$ENV_FILE"
        ok "Added $key"
    fi
}
# The UDP dump port accepts only the sensor network and listens only on the router's LAN address; routers installed before this get
# the router's own LAN. Change them with ./install.sh or the gateway WebUI.
# shellcheck source=scripts/_lan.sh
. "$ROOT/scripts/_lan.sh"
_lan_bind="$(lan_bind)"; _lan_net="$(lan_network)"
# From the router's own LAN interface; if there is none to read, nothing is invented: the port then refuses to start and says why.
[ -z "$_lan_bind" ] || backfill UDP_INGRESS_BIND "$_lan_bind"
[ -z "$_lan_net" ] || backfill UDP_INGRESS_ALLOW_SOURCE "$_lan_net"
section_done

section "Docker storage preflight"
if [ "$(zenoh_mode)" = native ]; then
    ok "Native Zenoh mode: no Docker storage to check"
else
min_free_mb="${EFDI_UPDATE_MIN_FREE_MB:-2048}"
[[ "$min_free_mb" =~ ^[0-9]+$ ]] || fail "EFDI_UPDATE_MIN_FREE_MB must be a non-negative integer"
docker_root="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || true)"
docker_root="${docker_root:-/var/lib/docker}"
[ -d "$docker_root" ] || docker_root=/
free_mb="$(df -Pm "$docker_root" | awk 'NR == 2 {print $4}')"
[[ "$free_mb" =~ ^[0-9]+$ ]] || fail "Could not determine Docker storage free space"
if (( free_mb < min_free_mb )); then
    docker system df 2>/dev/null || true
    fail "Only ${free_mb} MiB free on Docker storage; ${min_free_mb} MiB required"
fi
ok "Docker storage preflight: ${free_mb} MiB free"
fi
section_done

section "Router image build"
if [ "$(zenoh_mode)" = native ]; then
    ok "The router runs without a container here: no image"
elif _image="$(docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" config --images zenoh-router)" && [ "$FORCE" = 0 ] \
    && docker image inspect "$_image" >/dev/null 2>&1; then      # a router with other content has another name (tests/test_update_flow.py)
    ok "The router image is here: $_image"
else    # while the old router still runs: building takes minutes, and a build that fails has changed nothing
    docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" build zenoh-router || fail "Router image build failed"
fi
section_done

section "Python packages"
# New ones are fetched while the old router still runs: over a weak link that takes minutes, and a cut there has changed nothing.
if [ ! -x "$PYTHON" ]; then
    python3 -m venv "$ROOT/compose/venv"
fi
pip_dep_args "$ROOT" "$ROOT/compose/requirements.txt"
PIP_FROM=()
if "$PYTHON" -m pip install --dry-run --no-index --disable-pip-version-check "${PIP_DEP_ARGS[@]}" >/dev/null 2>&1; then
    ok "All packages are here"
else
    _wheels="$(mktemp -d)"
    run_spin "Fetching Python packages" "Python packages fetched" \
        "$PYTHON" -m pip download --disable-pip-version-check -d "$_wheels" "${PIP_DEP_ARGS[@]}" \
        || fail "Python packages could not be fetched"
    PIP_FROM=(--no-index --find-links "$_wheels")
fi
section_done

section "Shutdown"
# Stop everything before anything is changed, remembering what was on, so the update never swaps files under a running
# service and the same set comes back afterwards. The saved launcher selection and all state are kept.
PID_DIR="${POD_STATE_DIR}/.pids"
RUNNING_NATIVE=""
for pid_file in "$PID_DIR"/*.pid; do
    [ -f "$pid_file" ] || continue
    kill -0 "$(cat "$pid_file" 2>/dev/null)" 2>/dev/null || continue
    name="$(basename "$pid_file" .pid)"
    RUNNING_NATIVE="${RUNNING_NATIVE:+$RUNNING_NATIVE,}$name"
done
# When a failed update goes back (below), only a part of it runs, or nothing: what ran before that update belongs to the list too.
EFDI_RESTORE_RUNNING="$(tr ', ' '\n' <<<"$RUNNING_NATIVE,${EFDI_RESTORE_RUNNING:-}" | sort -u | sed '/^$/d' | paste -sd,)"
export EFDI_RESTORE_RUNNING
ROUTER_WAS_UP=0
zenoh_is_up && ROUTER_WAS_UP=1
info "Running before the update — native: ${RUNNING_NATIVE:-none}; router: $([ "$ROUTER_WAS_UP" = 1 ] && echo up || echo down)"
ACL_BACKUP=""
restore_acl() { [ -z "$ACL_BACKUP" ] || { cat "$ACL_BACKUP" > "$ZENOH_CONFIG"; warn "The router did not start with the changed config — the previous one was put back"; }; }
# Called by _update_exit: no step after this point may leave the router down.
restore_previous() {
    # Nobody is beside an edge in the field, and without its router no command from the gateway reaches it: it goes back by itself. A failed health
    # check alone does not come here: the router runs then.
    local good
    if [ "$ROLLBACK" = 0 ] && good="$(release_before "$_previous_file" "$_deployed_file")" && [ -n "$good" ]; then
        warn "This version does not run here — going back to $(git describe --tags --always "$good" 2>/dev/null)"
        restore_acl
        printf '%s\n' "$good" > "$_previous_file"
        rm -f "$_deployed_file"     # else the run below finds nothing to do
        if bash "$ROOT/scripts/update.sh" --rollback --yes; then
            # an older update.sh does not know the list of before: what a person had started by hand
            EFDI_NONINTERACTIVE=1 "$ROOT/scripts/start.sh" --restore >/dev/null 2>&1 || true
            warn "Not updated. The version before runs again: $(release_describe)"
            return
        fi
    fi
    warn "Update step failed — starting the previous services again"
    [ "$ROUTER_WAS_UP" != 1 ] || zenoh_up >/dev/null 2>&1 || true
    EFDI_NONINTERACTIVE=1 "$ROOT/scripts/start.sh" --restore >/dev/null 2>&1 || true
}
STOPPED=1
"$ROOT/scripts/stop.sh" native
zenoh_down
ok "Everything stopped"
section_done

section "Python dependencies"
run_spin "Synchronizing Python dependencies" "Python dependencies synchronized" \
    "$PYTHON" -m pip install --disable-pip-version-check "${PIP_FROM[@]}" "${PIP_DEP_ARGS[@]}" \
    || fail "Python dependency installation failed"
section_done

section "Infrastructure restart"
# install.sh renders the router config once, so an older router never gets ACL changes from the template: add the liveliness types
# (presence tokens) if they are missing. A copy of the old config is kept and put back if the router does not come up.
# patch_config <what> <script> <arguments>: the script answers 0 (nothing to do), 10 (config changed, it names its backup) or anything else.
# The FIRST backup is the one to go back to: a later step's backup already holds the earlier change.
patch_config() {
    local what="$1" out rc=0; shift
    out="$(python3 "$@" 2>&1)" || rc=$?
    case "$rc" in
        0)  ;;
        10) [ -n "$ACL_BACKUP" ] || ACL_BACKUP="$(sed -n 's/.*backup //p' <<<"$out")"; ok "$what: $out" ;;
        *)  warn "$what not applied: $out" ;;
    esac
}
patch_config "Router ACL" "$ROOT/scripts/patch_acl.py" "$ZENOH_CONFIG"
# Edge-to-edge mesh from compose/.env (dormant when both are empty); same backup-and-restore as the ACL patch above.
_mesh_env() { sed -n "s/^$1=//p" "$ENV_FILE" 2>/dev/null | tail -1 | sed "s/^['\"]//; s/['\"]$//"; }
patch_config "Edge mesh" "$ROOT/scripts/mesh_config.py" "$ZENOH_CONFIG" --peers "$(_mesh_env EDGE_MESH_PEERS)" --keys "$(_mesh_env EDGE_MESH_KEYS)" \
    --state "${POD_STATE_DIR}/mesh.json" --upstream "$(_mesh_env EDGE_MESH_UPSTREAM)"
# Small OS journal (little RAM, flash): scripts/install-journald-cap.sh, EFDI_JOURNAL_MAX / EFDI_JOURNAL_RUNTIME_MAX in compose/.env.
"$ROOT/scripts/install-journald-cap.sh" || warn "journal cap not set (see scripts/install-journald-cap.sh)"
# CRL check (EFDI_CRL_MIRRORS in compose/.env; off while it is empty): refresh the hourly fetch, then keep revocation_list in step with
# the CRL file (zenohd does not start when the file it names is missing). Same backup-and-restore as above.
if [ -n "$(_mesh_env EFDI_CRL_MIRRORS)" ]; then
    "$ROOT/scripts/install-crl-fetch.sh" || warn "CRL fetch not installed (see scripts/install-crl-fetch.sh)"
fi
patch_config "CRL check" "$ROOT/scripts/crl_config.py" "$ZENOH_CONFIG"
info "Recreating the router if its config changed..."
if [ "$(zenoh_mode)" = native ]; then
    zenoh_up || { restore_acl; dump_service_logs "$COMPOSE_FILE" "$ENV_FILE"; fail "Router restart failed"; }
else
docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" up -d --remove-orphans zenoh-router \
    || { restore_acl; dump_service_logs "$COMPOSE_FILE" "$ENV_FILE"; fail "Router restart failed"; }
fi
ok "Router restarted"

info "Starting the control-plane processes that were running (plus the saved selection)..."
EFDI_NONINTERACTIVE=1 "$ROOT/scripts/start.sh" --restore
_dead="$(release_dead "$PID_DIR" "$EFDI_RESTORE_RUNNING")"
[ -z "$_dead" ] || fail "These programs ran before the update and do not run now: $_dead (see ${POD_STATE_DIR}/logs)"
STOPPED=0
ok "Native runtime restored"
section_done

section "Router session check"
# A router can keep listening while it refuses every new Zenoh session (the services then loop on "Unable to connect to any of
# [tcp/127.0.0.1:7448]"). Open a real session the way a service does; if that fails, restart the router and the services once so an
# update never ends with every feed dark.
router_session_ok() {
    PYTHONPATH="$ROOT/transformer:$ROOT/transformer/control:$ROOT/compose:$ROOT/compose/control" timeout 20 "$PYTHON" -c \
        'from protocols.vendors.random.gateway import open_session; open_session().close()' >/dev/null 2>&1
}
router_ok=0
for _ in 1 2 3 4; do
    router_session_ok && { router_ok=1; break; }
    sleep 5
done
if [ "$router_ok" -eq 1 ]; then
    ok "Zenoh router accepts sessions"
else
    warn "Zenoh router refuses new sessions — restarting it and the services"
    STOPPED=1
    "$ROOT/scripts/stop.sh" native
    zenoh_restart || fail "Zenoh router restart failed"
    _until=$((SECONDS + 90))      # an attempt itself may take 20 s
    while (( SECONDS < _until )); do router_session_ok && { router_ok=1; break; }; sleep 2; done
    [ "$router_ok" -eq 1 ] || fail "Zenoh router still refuses sessions after a restart"
    EFDI_NONINTERACTIVE=1 "$ROOT/scripts/start.sh" --restore
    STOPPED=0
    ok "Zenoh router restarted, services restored"
fi
section_done

section "Health check"
if ! EFDI_NONINTERACTIVE=1 bash "$ROOT/scripts/health.sh"; then
    fail "Health check failed after update — see output above"
fi
section_done

if [ "$OS_PATCH" = 1 ]; then
    section "Host OS patching"
    os_patch || true
    section_done
fi

git rev-parse HEAD > "${POD_STATE_DIR}/deployed-commit"    # what the next run compares against (see "Nothing to update" above)
sync
echo -e "\n${G}${_SECTION_RULE}${NC}"
echo -e "${G}${BOLD}  EFDI-EDGE UPDATE COMPLETED SUCCESSFULLY${NC}"
echo -e "${G}${_SECTION_RULE}${NC}\n"
printf '  Version: %s   (go back: scripts/update.sh --rollback)\n' "$(release_describe)"
printf '  %bLogs:%b  tail -f "%s"\n\n' \
    "$DIM" "$NC" "\${POD_STATE_DIR}/logs/<service>.log"
