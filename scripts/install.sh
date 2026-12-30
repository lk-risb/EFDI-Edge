#!/usr/bin/env bash
# install.sh — EFDI-Edge router installer
# Configures compose/.env and the Python venv, asks which ports to take data from, and starts the Zenoh router and its services.
# The router works with a gateway (it then gets a certificate and is managed from there) or on its own.
# Run as the deployment user (not root) on bare-metal Debian.
#
# Unattended (Ansible, scripts): EFDI_INSTALL_UNATTENDED=1 stops every prompt reading the terminal; each answers from the environment
# variable named like the value it sets (see scripts/_ask.sh). The fixed questions have their own variables:
#   EDGE_MODE=gateway|t2|standalone          (default gateway)
#   UDP_INGRESS_PORT=50000,50010|none        (sensors on the network)
#   EDGE_LOCAL_PORTS=udp:50020,aartos:54664  (programs on this machine; default none)
#   EFDI_INSTALL_ACTION=reconfigure|cancel   (an installation already exists)
#   EFDI_INSTALL_CONNECT=yes|no              (join NetBird now; the setup key comes from NETBIRD_SETUP_KEY)
#   EFDI_INSTALL_YES=1                       (accept the final "Proceed?")
# Secrets are never defaults: pass them at run time. The first clone comes from EFDI_REPO_URL (default: the GitHub repository).

# Intended patterns: package lists are split on purpose (SC2086), section() is called through the helpers (SC2317), A && B || C is used as a short if (SC2015), os-release is sourced from the host (SC1091), and ZENOH_CONNECT_ENDPOINTS holds literal JSON for envsubst (SC2089/SC2090).
# shellcheck disable=SC1091,SC2086,SC2317,SC2015,SC2089,SC2090

set -euo pipefail

# $USER isn't always exported (minimal containers, some non-login shells) —
# with `set -u` that turns every usage below into a hard crash.
USER="${USER:-$(whoami)}"

REPO_URL="${EFDI_REPO_URL:-https://github.com/lk-risb/EFDI-Edge.git}"
INSTALL_DIR="${INSTALL_DIR:-/edge}"   # named after the role (/gateway, /edge, /router)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." 2>/dev/null && pwd || echo "$PWD")"
ENV_FILE="$SCRIPT_DIR/compose/.env"
COMPOSE_FILE="$SCRIPT_DIR/compose/docker-compose.yml"
VENV="$SCRIPT_DIR/compose/venv"

# ── OS package manager detection (Debian apt is the primary target; dnf kept
# for parity with the parent EFDI repo's own installer) — used throughout
# this script so a bare host with none of git/Python/Docker pre-installed
# can still complete `./install.sh` unattended. ─────────────────────────────
PKG_MGR=""
if command -v apt-get >/dev/null 2>&1; then PKG_MGR="apt"
elif command -v dnf >/dev/null 2>&1; then PKG_MGR="dnf"
fi

# Docker publishes separate apt repos per distro (different signing metadata,
# different codename lists) — "apt" alone doesn't distinguish Debian from
# Ubuntu, so read the real distro ID for the one step that needs it.
DISTRO_ID=""
OS_RELEASE="${EFDI_OS_RELEASE:-/etc/os-release}"
[ -f "$OS_RELEASE" ] && DISTRO_ID="$(sed -n 's/^ID="\{0,1\}\([^"]*\)"\{0,1\}$/\1/p' "$OS_RELEASE")"

# pkg_install <apt-package-list> <dnf-package-list> — either list may be empty
# when a package only exists under one distro family.
pkg_install() {
    local apt_pkgs="$1" dnf_pkgs="$2"
    case "$PKG_MGR" in
        apt) [ -n "$apt_pkgs" ] && sudo apt-get update -qq && sudo apt-get install -y -qq $apt_pkgs ;;
        dnf) [ -n "$dnf_pkgs" ] && sudo dnf install -y -q $dnf_pkgs ;;
        *) return 1 ;;
    esac
}

# Match the parent EFDI repo's curl-pipe bootstrap behavior: install into a
# normal git checkout, then re-exec the checked-in installer.
if [ ! -f "$COMPOSE_FILE" ]; then
    echo "Bootstrapping — cloning repo to $INSTALL_DIR ..."
    if ! command -v git >/dev/null 2>&1; then
        pkg_install git git
    fi
    command -v git >/dev/null 2>&1 || {
        echo "git is required to install EFDI-Edge and could not be auto-installed (no apt or dnf found)." >&2
        exit 1
    }
    # a top-level folder needs root once; it then belongs to the installing (service) user
    [ -d "$INSTALL_DIR" ] || sudo install -d -o "$USER" -g "$(id -gn)" -m 755 "$INSTALL_DIR"
    if [ -d "$INSTALL_DIR/.git" ]; then
        git -C "$INSTALL_DIR" pull --ff-only
    else
        git clone "$REPO_URL" "$INSTALL_DIR"
    fi
    git -C "$INSTALL_DIR" submodule update --init
    exec bash "$INSTALL_DIR/scripts/install.sh" </dev/tty
fi

# Safe here (never earlier): bash is now reading this script from a real file,
# not from the pipe `curl | bash` hands it — the branch above already re-execs
# with `</dev/tty` for that case. Reassigning stdin before this point would
# yank the script's own source out from under bash mid-read, breaking curl's
# write with an EPIPE (`curl: (23) Failure writing output to destination`).
[ -t 0 ] || exec < /dev/tty 2>/dev/null || true

# ── Colours ───────────────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
# NATO flag blue #004990: exact on a truecolor terminal, the nearest 256-colour entry (24) on an xterm-256color one, standard blue on a plain console (a Linux console has no 24-bit colour and would show cyan)
case "${COLORTERM:-}" in *truecolor*|*24bit*) _NB='\033[38;2;0;73;144m' ;; *) if [ "$(tput colors 2>/dev/null || echo 8)" -ge 256 ] 2>/dev/null; then _NB='\033[38;5;24m'; else _NB='\033[0;34m'; fi ;; esac
NATO_BLUE="$_NB"; BOLD='\033[1m'; NC='\033[0m'
ok()      { echo -e "${GREEN}[✓]${NC} $*"; }
info()    { echo -e "${NATO_BLUE}[*]${NC} $*"; }
warn()    { echo -e "${YELLOW}[!]${NC} $*"; }
err()     { echo -e "${RED}[✗]${NC} $*"; exit 1; }
section() { echo -e "\n${NATO_BLUE}── $* ──────────────────────────────────────────────────────${NC}"; }

dump_service_logs() {
    echo -e "\n${NATO_BLUE}[*]${NC} Service logs (diagnosing the failure above):\n"
    if [ "$(zenoh_mode)" = native ]; then zenoh_logs; return; fi
    docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" ps -a 2>&1 || true
    echo ""
    docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" logs --no-log-prefix --tail=80 2>&1 || true
}

# shellcheck source=scripts/_ask.sh
. "$SCRIPT_DIR/scripts/_ask.sh"
# shellcheck source=scripts/_netbird.sh
. "$SCRIPT_DIR/scripts/_netbird.sh"
# shellcheck source=scripts/_deps.sh
. "$SCRIPT_DIR/scripts/_deps.sh"
# shellcheck source=scripts/_lan.sh
. "$SCRIPT_DIR/scripts/_lan.sh"
# shellcheck source=scripts/_release.sh
. "$SCRIPT_DIR/scripts/_release.sh"
# transformer/ is empty after a plain `git clone`
[ -f "$SCRIPT_DIR/transformer/main.py" ] || (cd "$SCRIPT_DIR" && release_modules) || err "transformer/ is missing: git submodule update --init"

# Before anything is changed, keep a copy of what an earlier install left, so a failed run can be undone with scripts/restore-install.sh.
backup_install_state() {
    [ -f "$ENV_FILE" ] || [ -d "${POD_STATE_DIR}/zenoh" ] || return 0
    local dir
    dir="${POD_STATE_DIR}/backups/install-$(date -u +%Y%m%dT%H%M%SZ)"
    ( umask 077
      mkdir -p "$dir/zenoh" "$dir/certs"
      [ -f "$ENV_FILE" ] && cp -a "$ENV_FILE" "$dir/compose.env"
      [ -f "${POD_STATE_DIR}/zenoh/config.json5" ] && cp -a "${POD_STATE_DIR}/zenoh/config.json5" "$dir/zenoh/config.json5"
      [ -d "${POD_STATE_DIR}/zenoh/tls" ] && cp -a "${POD_STATE_DIR}/zenoh/tls" "$dir/zenoh/tls"
      [ -d "${BUNDLE_DIR}/efdi" ] && cp -a "${BUNDLE_DIR}/efdi" "$dir/certs/efdi"
      true )
    # keep the five newest
    find "${POD_STATE_DIR}/backups" -maxdepth 1 -type d -name 'install-*' 2>/dev/null | sort | head -n -5 | while read -r old; do rm -r "$old"; done
    ok "Backed up the current install to $dir (scripts/restore-install.sh $dir goes back)"
}
# shellcheck source=scripts/_zenoh.sh
. "$SCRIPT_DIR/scripts/_zenoh.sh"

# ── OS facts first, in the RutOS login-banner layout ─────────────────────
# shellcheck source=scripts/_banner.sh
[[ -f "$SCRIPT_DIR/scripts/_banner.sh" ]] && { . "$SCRIPT_DIR/scripts/_banner.sh"; os_banner; }

# ── Banner ──────────────
echo -e "${NATO_BLUE}"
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
echo "  Takes data from sensors and programs and puts it into Zenoh."
echo "  Works with a gateway, or on its own."
echo ""

# Numbered, framed step banners (
# "====\n[N/TOTAL] Title...\n====" style), overriding the plain underlined
# section() defined above for the rest of this script.
TOTAL_STEPS=11
STEP=0
SECTION_TITLE=""
_SECTION_RULE="$(printf '=%.0s' $(seq 1 70))"
section() {
    STEP=$((STEP + 1))
    SECTION_TITLE="$*"
    echo -e "\n${NATO_BLUE}${_SECTION_RULE}${NC}"
    echo -e "${NATO_BLUE}[$STEP/$TOTAL_STEPS] ${SECTION_TITLE}...${NC}"
    echo -e "${NATO_BLUE}${_SECTION_RULE}${NC}\n"
}
section_done() { ok "[$STEP/$TOTAL_STEPS] ${SECTION_TITLE} COMPLETED."; }

# ── Existing installation ────────────────────────────────────────────────────
if [ -f "$ENV_FILE" ]; then
    echo -e "\n${NATO_BLUE}── Existing installation ──────────────────────────────────────${NC}"
    echo "  [C] Reconfigure (re-run this installer)"
    echo "  [Q] Cancel"
    _EXISTING_ACTION="${EFDI_INSTALL_ACTION:-}"          # reconfigure | cancel
    [ -n "$_EXISTING_ACTION" ] || read -rp "  Action [C/q]: " _EXISTING_ACTION
    # Whole words and single letters only: "reconfigure" used to hit the [Cc]* pattern's neighbour and "cancel" matched it, so an
    # unattended reconfigure aborted and an unattended cancel reconfigured.
    case "${_EXISTING_ACTION:-C}" in
        reconfigure|[Cc]|[Rr]) ;;
        *) echo "Aborted."; exit 0 ;;
    esac
fi

# ── OS update ─────────────────────────────────────────────────────────────────
section "OS update"
case "$PKG_MGR" in
    apt) sudo apt-get update -qq && sudo apt-get upgrade -y -qq ;;
    dnf) sudo dnf upgrade -y -q ;;
    *) warn "No supported package manager (apt/dnf) found — skipping OS update." ;;
esac

# The OS has its own track from here on: unattended SECURITY upgrades, no automatic reboot (scripts/_os.sh). EFDI_OS_AUTO_SECURITY=0 leaves the host alone.
if [ "${EFDI_OS_AUTO_SECURITY:-1}" = 1 ] && [ "$PKG_MGR" = apt ]; then
    # shellcheck source=scripts/_os.sh
    . "$SCRIPT_DIR/scripts/_os.sh"
    os_auto_security || warn "Unattended security upgrades were not enabled; patch the OS yourself (update.sh --os)."
fi

REBOOT_NEEDED=0
[ -f /var/run/reboot-required ] && REBOOT_NEEDED=1
if [ "$PKG_MGR" = "dnf" ] && command -v needs-restarting &>/dev/null; then
    sudo needs-restarting -r &>/dev/null || REBOOT_NEEDED=1
fi
if (( REBOOT_NEEDED )); then
    ok "System updated."
    warn "A reboot is required (kernel or core library update) — reboot, then re-run ./install.sh to continue."
    ! _unattended || exit 3        # not installed yet
    exit 0
fi
ok "System up to date."
section_done

# ── Prerequisites ─────────────────────────────────────────────────────────────
section "Prerequisites"

# Sets PYTHON/PY_VER if a 3.10+ interpreter is found; returns 1 otherwise.
detect_python() {
    for py in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
        if command -v "$py" &>/dev/null; then
            PY_VER=$("$py" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null) || continue
            PY_MAJ=${PY_VER%%.*}; PY_MIN=${PY_VER#*.}
            if (( PY_MAJ > 3 || (PY_MAJ == 3 && PY_MIN >= 10) )); then
                PYTHON="$py"; return 0
            fi
        fi
    done
    return 1
}

if ! detect_python; then
    info "Python 3.10+ not found — installing…"
    pkg_install "python3 python3-venv python3-pip" "python3.11 python3.11-pip" \
        || err "Python 3.10+ required and no supported package manager (apt/dnf) found — install it manually and re-run."
    detect_python || err "Python 3.10+ still not found after installing — install it manually and re-run."
fi
ok "Python ${PY_VER} ($PYTHON)"

# Debian split venv+pip support out of the base python3 package — ensure both
# unconditionally, idempotent, a no-op if already present (see the parent
# EFDI repo's own install.sh for the exact failure this avoids).
if ! "$PYTHON" -m ensurepip --version &>/dev/null; then
    info "Installing venv/pip support for ${PYTHON}…"
    pkg_install "python3-venv python3-pip" "python3-pip" \
        || warn "Could not install python3-venv/python3-pip automatically — venv creation below may fail."
fi

DOCKER_JUST_INSTALLED=0
if [ "$(zenoh_mode)" = native ]; then
    # No Docker here (the Debian pod container on a Teltonika router): the router is the zenohd binary the image carries.
    [ -x "$ZENOH_BIN" ] || err "zenohd not found at $ZENOH_BIN — build the pod image (docker/pod/Dockerfile) or set EFDI_ZENOHD."
    ok "Native Zenoh router: $("$ZENOH_BIN" --version 2>/dev/null | head -1)"
else
if ! command -v docker &>/dev/null; then
    info "Docker not found — installing from the official Docker repository (not distro-bundled docker.io)…"
    case "$PKG_MGR" in
        apt)
            # Docker publishes a separate apt repo per distro (Ubuntu vs
            # Debian) — default to the Debian repo, since Debian is this
            # project's actual target; only Ubuntu itself gets its own repo.
            _docker_apt_distro="debian"
            [ "$DISTRO_ID" = "ubuntu" ] && _docker_apt_distro="ubuntu"
            sudo install -m 0755 -d /etc/apt/keyrings
            sudo curl -fsSL --retry 3 --retry-delay 2 "https://download.docker.com/linux/${_docker_apt_distro}/gpg" -o /etc/apt/keyrings/docker.asc
            sudo chmod a+r /etc/apt/keyrings/docker.asc
            echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/${_docker_apt_distro} $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
                | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
            sudo apt-get update -qq
            sudo apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
            ;;
        dnf)
            sudo dnf -y -q install dnf-plugins-core
            sudo dnf config-manager --add-repo https://download.docker.com/linux/rhel/docker-ce.repo
            sudo dnf install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
            sudo systemctl enable --now docker
            ;;
        *) err "Docker not found and no supported package manager (apt/dnf) found — install it manually and re-run." ;;
    esac
    command -v docker &>/dev/null || err "Docker installation failed — install it manually and re-run."
    sudo groupadd docker 2>/dev/null || true
    sudo usermod -aG docker "$USER"
    DOCKER_JUST_INSTALLED=1
fi
ok "Docker $(docker --version | awk '{print $3}' | tr -d ,)"

COMPOSE_VER=$(docker compose version --short 2>/dev/null || echo "")
if [ -z "$COMPOSE_VER" ]; then
    info "Docker Compose v2 plugin not found — installing…"
    pkg_install "docker-compose-plugin" "docker-compose-plugin" \
        || err "Docker Compose v2 plugin not found and no supported package manager (apt/dnf) found — install it manually and re-run."
    COMPOSE_VER=$(docker compose version --short 2>/dev/null || echo "")
fi
[ -n "$COMPOSE_VER" ] || err "Docker Compose v2 plugin still not found after install attempt."
ok "Docker Compose $COMPOSE_VER"
fi

if ! command -v openssl &>/dev/null; then
    info "openssl not found — installing…"
    pkg_install "openssl" "openssl" \
        || err "openssl is required for router enrollment and could not be auto-installed — install it manually and re-run."
fi
ok "openssl $(openssl version | awk '{print $2}')"

if ! command -v envsubst &>/dev/null; then
    info "envsubst not found — installing (gettext)…"
    pkg_install "gettext-base" "gettext" \
        || err "envsubst is required to render the Zenoh router config and could not be auto-installed — install gettext manually and re-run."
fi

# The user was just added to the docker group — that membership only applies
# to new login sessions, not this one, so any docker command below would fail
# with a permission error. Rather than fight that with newgrp/sg tricks in a
# non-interactive script, stop here and ask for a fresh session.
if (( DOCKER_JUST_INSTALLED )); then
    echo ""
    ok "Docker installed — added $USER to the docker group."
    warn "Log out and back in (or reboot), then re-run ./install.sh to continue."
    ! _unattended || exit 3        # not installed yet
    exit 0
fi
section_done

# ── Part of the stack, or on its own ──────────────────────────────────────────
section "Mode"
echo "  1) Stack: the data goes to a gateway, which translates it and manages this router. Needs a certificate."
echo "  2) Standalone: a Zenoh router and the translator on this machine. Needs no gateway or certificate; can send on to another router."
_had_mode="$(env_value EDGE_MODE)"
case "$_had_mode" in standalone) _mode_default=2 ;; *) _mode_default=1 ;; esac
ask EDGE_MODE "1 or 2" "$_mode_default"
case "$EDGE_MODE" in
    1|stack)
        echo "  1) Directly to the gateway, over the NetBird mesh"
        echo "  2) Through a T2 (an intermediate router); this machine only has to reach the T2"
        [ "$_had_mode" = t2 ] && _parent_default=2 || _parent_default=1
        ask EDGE_PARENT "1 or 2" "$_parent_default"
        case "$EDGE_PARENT" in
            1|gateway) EDGE_MODE=gateway ;;
            2|t2) EDGE_MODE=t2 ;;
            *) warn "EDGE_PARENT '$EDGE_PARENT': answer 1 or 2 (gateway or t2)."; exit 2 ;;
        esac ;;
    gateway|t2) ;;
    2|standalone) EDGE_MODE=standalone ;;
    *) warn "EDGE_MODE '$EDGE_MODE': answer 1 or 2 (stack or standalone)."; exit 2 ;;
esac
[ "$EDGE_MODE" != t2 ] || warn "This router drops its data until the gateway's first command arrives through the T2: the T2 must pass commands on. A T2 without a gateway: choose 2 (standalone) and give its address, or use scripts/edge.py install --join."
ok "Mode: $EDGE_MODE"
section_done

# ── Networking (NetBird mesh) ──────────────────────────────────────────────────
# This router reaches its parent zenoh-gateway over the same mesh VPN every
# other EFDI pod uses.
section "Networking"
_NB_IFACE="${EFDI_NETBIRD_IFACE:-wt0}"
_NB_IP=$(ip addr show "$_NB_IFACE" 2>/dev/null | awk '/inet / {print $2}' | cut -d/ -f1 | head -1) || true

if [ "$EDGE_MODE" != gateway ]; then
    ok "No mesh network needed"
elif [ -n "$_NB_IP" ]; then
    ok "NetBird connected ($_NB_IP)"
elif [ "${EFDI_NETWORK_ISOLATED:-0}" = 1 ]; then
    ok "isolated pod network: NetBird runs on the host, the pod reaches it through the router"
elif [ "$(zenoh_mode)" = native ]; then
    # The Debian pod shares the host's network; NetBird runs on the host (the Teltonika), not in this container.
    err "No NetBird interface '$_NB_IFACE' visible. Connect NetBird on the router itself and check the pod runs with --network host (another interface name: set EFDI_NETBIRD_IFACE)."
else
    echo "  This router reaches the zenoh-gateway and other EFDI nodes over NetBird —"
    echo "  the only mesh VPN this project uses. NetBird is not connected on this host yet."
    echo ""
    while true; do
        _VPN_ACTION="${EFDI_INSTALL_CONNECT:-}"          # yes | no
        [ -n "$_VPN_ACTION" ] || read -rp "$(echo -e "  ${BOLD}Connect now?${NC} [Y]es / [N]o (manual/offline): ")" _VPN_ACTION
        case "${_VPN_ACTION:-Y}" in
            [Yy]*)
                ask NETBIRD_PEER_NAME "NetBird peer name (how this machine is called on the mesh)" "${PARTNER_NAMESPACE:-$(hostname -s)}"
                ask_key NETBIRD_SETUP_KEY "NetBird setup key (NetBird dashboard → Setup Keys)"
                ask_key NETBIRD_MGMT_URL "Self-hosted management URL (leave blank for NetBird Cloud)"
                info "Installing NetBird and joining the mesh…"
                nb_join "$NETBIRD_PEER_NAME" || err "NetBird step failed (see above); fix it and re-run."
                ok "NetBird connected ($(nb_ip))"
                break
                ;;
            [Nn]*)
                warn "Skipping — this router will only reach a local Zenoh router until connected manually."
                break
                ;;
            *) echo "    Enter Y or N" ;;
        esac
    done
fi
section_done

# ── Pod state directory ───────────────────────────────────────────────────────
section "Router state directory"
echo "  Zenoh router config, TLS material, and logs live here."
EXISTING_POD_STATE=""
if [ -f "$ENV_FILE" ]; then
    EXISTING_POD_STATE=$(grep '^POD_STATE_DIR=' "$ENV_FILE" | head -1 | cut -d= -f2- | tr -d '[:space:]')
fi
while true; do
    ask POD_STATE_DIR "POD_STATE_DIR" "${EXISTING_POD_STATE:-$HOME/efdi-edge-state}"
    # An absolute path of plain characters only: a stray key press (an arrow key types ESC [ D) once became a folder name here.
    [[ "$POD_STATE_DIR" =~ ^/[A-Za-z0-9._/-]+$ ]] && break
    warn "POD_STATE_DIR must be an absolute path of letters, digits and . _ / - only (got: ${POD_STATE_DIR@Q})."
    ! _unattended || exit 2
done
BUNDLE_DIR="${POD_STATE_DIR}/certs"
# The router's ports: what is said now, else what was set before, else the usual ones.
ZENOH_LISTEN_PORT="${ZENOH_LISTEN_PORT:-$(env_value ZENOH_LISTEN_PORT)}"; export ZENOH_LISTEN_PORT="${ZENOH_LISTEN_PORT:-7447}"
ZENOH_LOCAL_TCP_PORT="${ZENOH_LOCAL_TCP_PORT:-$(env_value ZENOH_LOCAL_TCP_PORT)}"; export ZENOH_LOCAL_TCP_PORT="${ZENOH_LOCAL_TCP_PORT:-7448}"
ZENOH_LOCAL_ENDPOINT="tcp/127.0.0.1:${ZENOH_LOCAL_TCP_PORT}"
EDGE_MESH_NET="${EDGE_MESH_NET:-$(env_value EDGE_MESH_NET)}"
section_done

# ── Enrollment — this is what makes the central zenoh-gateway able to see
# ── and control this router ───────────────────────────────────────────────
# No private key ever leaves this box: scripts/pki/enroll-router.sh generates
# its CA/transport/policy-signer keys locally, sends only CSRs to the
# parent's zenoh-admin WebUI (its /api/pki/enroll route), and receives back
# signed certificates.
# Remote control comes later, as signed commands over Zenoh (edge-control).
section "Name, connection and data ports"
if [ "$EDGE_MODE" = gateway ]; then
    ask GATEWAY_WEBUI_URL "Gateway WebUI base URL (e.g. https://gateway.example.org)"
else
    GATEWAY_WEBUI_URL=""
fi
ask PARTNER_NAMESPACE "This router's namespace (short identifier ending in -edge, e.g. site-alpha-radar-edge)" "$([[ "${NETBIRD_PEER_NAME:-}" == *-edge ]] && echo "$NETBIRD_PEER_NAME")"
# The name becomes the router's certificate name, and the gateway tells layers apart by its ending (-gateway, -inter, -edge): an edge
# router is restricted to sending data up only when its name ends in -edge, so a router named otherwise is refused here.
while ! [[ "${PARTNER_NAMESPACE,,}" == *-edge ]]; do
    [ -t 0 ] || err "PARTNER_NAMESPACE '$PARTNER_NAMESPACE' must end in -edge (layer naming: -gateway, -inter, -edge)."
    warn "'$PARTNER_NAMESPACE' does not end in -edge. The ending is what makes the gateway treat this router as an edge router."
    unset PARTNER_NAMESPACE
    ask PARTNER_NAMESPACE "This router's namespace (must end in -edge)"
done
# The router resolves names through its host's DNS. In the Debian pod on a Teltonika that resolver does not know the NetBird mesh
# names, so a name like tls/zenoh-gateway.example.org:7447 would never connect, silently. Ask again until the host resolves (or is an address).
while true; do
    if [ "$EDGE_MODE" = gateway ]; then
        ask ZENOH_FABRIC_ENDPOINT "Zenoh address of the gateway (e.g. tls/gateway1.example.org:7447, or tls/<NetBird IP>:7447)" "$(env_value ZENOH_FABRIC_ENDPOINT)"
    elif [ "$EDGE_MODE" = t2 ]; then
        ask ZENOH_FABRIC_ENDPOINT "Zenoh address of the T2 (e.g. tls/t2.example.org:7447)" "$(env_value ZENOH_FABRIC_ENDPOINT)"
    else
        ask_opt ZENOH_FABRIC_ENDPOINT "Another Zenoh router to send the data to (e.g. tls/router.example.org:7447; needs a certificate)" "$(env_value ZENOH_FABRIC_ENDPOINT)"
        [ -n "$ZENOH_FABRIC_ENDPOINT" ] || break
    fi
    # several gateways, separated by spaces: the router dials them all, so the data goes on when one is lost
    read -ra _ENDPOINTS <<< "$ZENOH_FABRIC_ENDPOINT"
    ZENOH_FABRIC_ENDPOINT="${_ENDPOINTS[*]}" _BAD=""
    for _ENDPOINT in "${_ENDPOINTS[@]}"; do
        if ! [[ "$_ENDPOINT" =~ ^(tls|quic)/[^\"\\]+:[0-9]{1,5}$ ]]; then
            _BAD=1; warn "Data leaves this machine only encrypted: write tls/<address>:<port>."; break
        fi
        _EP_HOST="${_ENDPOINT#*/}"; _EP_HOST="${_EP_HOST%:*}"
        if ! [[ "$_EP_HOST" =~ ^[0-9.]+$ ]] && ! getent hosts "$_EP_HOST" >/dev/null 2>&1 && [ -z "${EFDI_SKIP_DNS_CHECK:-}" ]; then
            _BAD=1; warn "'$_EP_HOST' does not resolve on this host (a mesh name may be unknown to its DNS). Enter the parent's NetBird address instead, e.g. tls/100.x.y.z:7447."; break
        fi
    done
    [ -n "$_BAD" ] || break
    ! _unattended || exit 2
done
# The managed namespace this router enrols under is <prefix>/<router namespace>, so with prefix XX/UNIT and namespace
# SITE-A-EDGE it is XX/UNIT/SITE-A-EDGE. The prefix used to be fixed to EFDI.
ask NAMESPACE_PREFIX "Namespace prefix of the fabric (full namespace = prefix/router namespace)" "${NAMESPACE_PREFIX:-$(_p="$(env_value NAMESPACE_PREFIX)"; echo "${_p:-EFDI}")}"
[[ "$NAMESPACE_PREFIX" =~ ^[A-Za-z0-9._/-]{1,512}$ ]] || err "Invalid namespace prefix (letters, digits, . _ / - only)."
export NAMESPACE_PREFIX

# Where the data comes from. scripts/data_ports.py checks every port (system ports, ports in use) and says why it refuses one.
_had_ports="$(env_value UDP_INGRESS_PORT)"; _had_local="$(env_value EDGE_LOCAL_PORTS)"
data_ports() { "$PYTHON" "$SCRIPT_DIR/scripts/data_ports.py" "$@"; }
# What sends data here now (data_ports.py find --listen; Linux). Offered only after a yes; without a person nothing is looked for or taken.
_heard=""
if ! _unattended && [ -t 0 ] && [ "${EFDI_LISTEN_S:-20}" != 0 ]; then
    _heard="$(data_ports find --listen "${EFDI_LISTEN_S:-20}" --settings "$ENV_FILE")" || _heard=""
    if [ -n "$_heard" ]; then
        printf '%s\n' "$_heard"
        read -rp "  Offer these as the answers below? [y/N]: " _yes
        [[ "$_yes" =~ ^[Yy] ]] || _heard=""
    fi
fi
heard() { sed -n "s/^$1=//p" <<<"$_heard"; }
_udp_default="$(heard UDP_INGRESS_PORT)"
_udp_default="${_udp_default:-${_had_ports:-50000}}"
UDP_INGRESS_MULTICAST_GROUP="${UDP_INGRESS_MULTICAST_GROUP:-$(heard UDP_INGRESS_MULTICAST_GROUP)}"
UDP_INGRESS_MULTICAST_INTERFACE="${UDP_INGRESS_MULTICAST_INTERFACE:-$(heard UDP_INGRESS_MULTICAST_INTERFACE)}"
UDP_INGRESS_MULTICAST_GROUP="${UDP_INGRESS_MULTICAST_GROUP:-$(env_value UDP_INGRESS_MULTICAST_GROUP)}"
UDP_INGRESS_MULTICAST_INTERFACE="${UDP_INGRESS_MULTICAST_INTERFACE:-$(env_value UDP_INGRESS_MULTICAST_INTERFACE)}"
while true; do
    while true; do
        ask UDP_INGRESS_PORT "UDP port(s) the sensors on the network send to, comma-separated, 1024 or higher (none: no such sensors)" "$_udp_default"
        _checked="$(data_ports network "$UDP_INGRESS_PORT" --ours "$_had_ports,$_had_local")" && { UDP_INGRESS_PORT="$_checked"; break; }
        ! _unattended || exit 2
    done
    _offered_local="$_had_local"
    if ! _unattended; then
        echo "  Data can also come from a program on this machine. Ports in use here now:"
        data_ports show
        _offered_local="$(heard EDGE_LOCAL_PORTS)"
        [ -n "$_offered_local" ] || _offered_local="$(data_ports find --ours "$_had_local")"      # an AARTOS that runs here is offered
    fi
    while true; do
        ask_opt EDGE_LOCAL_PORTS "Port(s) on this machine to take data from, comma-separated (none: no such program)" "$_offered_local"
        [ -n "$EDGE_LOCAL_PORTS" ] && [ "$EDGE_LOCAL_PORTS" != none ] || { EDGE_LOCAL_PORTS=""; break; }
        _checked="$(data_ports local "$EDGE_LOCAL_PORTS" --ours "$_had_local" --other "$UDP_INGRESS_PORT")" && { EDGE_LOCAL_PORTS="$_checked"; break; }
        ! _unattended || exit 2
    done
    [ "$UDP_INGRESS_PORT" = none ] && [ -z "$EDGE_LOCAL_PORTS" ] || break
    warn "There is no port to take data from: give at least one."
    ! _unattended || exit 2
done
# A network port takes data from anyone who can reach it, and plain UDP cannot carry a password, so the network is the check:
# listen only on the router's LAN address and accept only the sensor network (a /29 holds the router and up to 5 sensors).
if [ "$UDP_INGRESS_PORT" != none ]; then
    _udp_bind_default="$(env_value UDP_INGRESS_BIND)"
    _udp_allow_default="$(env_value UDP_INGRESS_ALLOW_SOURCE)"
    [ -z "$(heard UDP_INGRESS_BIND)" ] || _udp_bind_default="$(heard UDP_INGRESS_BIND)"
    [ -z "$(heard UDP_INGRESS_ALLOW_SOURCE)" ] || _udp_allow_default="$(heard UDP_INGRESS_ALLOW_SOURCE)"
    ask UDP_INGRESS_BIND "This router's address on the sensor network" "${_udp_bind_default:-$([ "${EFDI_NETWORK_ISOLATED:-0}" = 1 ] && echo 0.0.0.0 || lan_bind)}"
    ask UDP_INGRESS_ALLOW_SOURCE "Sensor network allowed to send (CIDR; the router's LAN is offered)" "${_udp_allow_default:-$(lan_network)}"
    [[ "$UDP_INGRESS_BIND" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || err "Invalid listen address (an IPv4 address)."
    [[ "$UDP_INGRESS_ALLOW_SOURCE" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}(/[0-9]{1,2})?(,[0-9]{1,3}(\.[0-9]{1,3}){3}(/[0-9]{1,2})?)*$ ]] \
        || err "Invalid sensor network (an IPv4 address or CIDR, comma-separated)."
fi
mkdir -p "$BUNDLE_DIR/efdi" "${POD_STATE_DIR}/pki"
# A router whose certificates were issued by hand (the parent has no router CA to enrol from) is installed from files placed in
# ${POD_STATE_DIR}/certs/efdi/ before running this script: <namespace>-cert.pem (leaf, with the intermediate CA after it is fine),
# <namespace>-key.pem and efdi-ca-root.pem (the CA certificates it trusts). Then there is no enrollment.
backup_install_state
_PRE="$BUNDLE_DIR/efdi"
_CERT_MODE=""
if [ -z "$ZENOH_FABRIC_ENDPOINT" ]; then
    ok "The data stays on this machine: no certificate needed"
elif ! { [ -f "$_PRE/${PARTNER_NAMESPACE}-cert.pem" ] && [ -f "$_PRE/${PARTNER_NAMESPACE}-key.pem" ] && [ -f "$_PRE/efdi-ca-root.pem" ]; }; then
    # Nothing placed by hand: the router can ask the step-ca for its certificate itself (it then renews it by itself, too), or enrol
    # with the parent gateway. For the step-ca, whoever holds the provisioner password makes a one-time token with
    # scripts/pki/new-token.sh and hands it over; the private key is made here and never leaves.
    echo "    1) ask the step-ca for the certificate now (needs a one-time token from scripts/pki/new-token.sh)"
    if [ "$EDGE_MODE" = gateway ]; then
        echo "    2) enrol with the gateway (enrollment token from its WebUI)"
        ask _CERT_MODE "How should this router get its certificate? (1 or 2)" "${EFDI_CERT_MODE:-1}"
    else
        echo "    or stop here (Ctrl-C) and put <name>-cert.pem, <name>-key.pem and efdi-ca-root.pem into $_PRE"
        _CERT_MODE=1
    fi
    case "$_CERT_MODE" in 1|2) ;; *) err "Answer 1 or 2." ;; esac
    if [ "$_CERT_MODE" = 1 ]; then
        ask EFDI_STEP_CA_URL "step-ca URL" "${EFDI_STEP_CA_URL:-$(env_value EFDI_STEP_CA_URL)}"
        ask _STEP_CA_FP "Fingerprint of the CA's root certificate (sha256, 64 hex digits)" "${EFDI_STEP_CA_FINGERPRINT:-}"
        ask_secret EFDI_STEP_TOKEN "step-ca token"
        "$SCRIPT_DIR/scripts/pki/request-cert.sh" "$EFDI_STEP_CA_URL" "$_STEP_CA_FP" "$PARTNER_NAMESPACE" "$_PRE" \
            || err "The step-ca did not issue the certificate — check the URL, the fingerprint and the token (valid a few minutes, usable once), then re-run."
        export EFDI_STEP_CA_URL
        EFDI_STEP_RENEW_ROOT_PATH="$_PRE/efdi-ca-root.pem"
    fi
fi
if [ -z "$ZENOH_FABRIC_ENDPOINT" ]; then
    :
elif [ -f "$_PRE/${PARTNER_NAMESPACE}-cert.pem" ] && [ -f "$_PRE/${PARTNER_NAMESPACE}-key.pem" ] && [ -f "$_PRE/efdi-ca-root.pem" ]; then
    openssl verify -untrusted "$_PRE/${PARTNER_NAMESPACE}-cert.pem" -CAfile "$_PRE/efdi-ca-root.pem" "$_PRE/${PARTNER_NAMESPACE}-cert.pem" >/dev/null 2>&1 \
        || err "The certificate in $_PRE does not verify against efdi-ca-root.pem — put the intermediate CA in that file (or after the leaf) and re-run."
    [ "$(openssl x509 -in "$_PRE/${PARTNER_NAMESPACE}-cert.pem" -noout -pubkey | sha256sum)" = "$(openssl pkey -in "$_PRE/${PARTNER_NAMESPACE}-key.pem" -pubout | sha256sum)" ] \
        || err "$_PRE/${PARTNER_NAMESPACE}-key.pem is not the key of ${PARTNER_NAMESPACE}-cert.pem."
    chmod 600 "$_PRE/${PARTNER_NAMESPACE}-key.pem"
    if [ "$_CERT_MODE" = 1 ] || [ -n "${EFDI_STEP_CA_URL:-$(env_value EFDI_STEP_CA_URL)}" ]; then
        ok "Using the certificates in $_PRE — issued by the step-ca; cert-renewer renews them"
    else
        ok "Using the certificates already in $_PRE — no enrollment (they must be renewed by hand)"
    fi
else
info "Enrolling — this box's private keys are generated locally and never leave it."
ask_secret EFDI_ENROLLMENT_TOKEN "Enrollment token"
EFDI_ENROLLMENT_TOKEN="$EFDI_ENROLLMENT_TOKEN" \
    "$SCRIPT_DIR/scripts/pki/enroll-router.sh" \
        "$GATEWAY_WEBUI_URL" "$PARTNER_NAMESPACE" "$BUNDLE_DIR/efdi" "${POD_STATE_DIR}/pki" "${POD_STATE_DIR}/zenoh" \
    || err "Enrollment failed — check the WebUI URL and token, then re-run."
ok "Enrolled as ${PARTNER_NAMESPACE} — certs written to $BUNDLE_DIR/efdi"
fi
section_done

# ── Stage certs where the zenoh-router CONTAINER can see them, and render
# ── its config ────────────────────────────────────────────────────────────
# docker-compose.yml bind-mounts ${POD_STATE_DIR}/zenoh/tls into the
# container at /etc/zenoh/tls — NOT compose/certs/efdi (that's for
# host-side Python processes, via EFDI_CERT_DIR). The
# enrolled identity is copied here so the router config below can
# reference container-internal paths.
section "Rendering Zenoh router config"
mkdir -p "${POD_STATE_DIR}/zenoh/tls" "${POD_STATE_DIR}/zenoh/rocksdb"
if [ -n "$ZENOH_FABRIC_ENDPOINT" ]; then
install -m 644 "$BUNDLE_DIR/efdi/${PARTNER_NAMESPACE}-cert.pem" "${POD_STATE_DIR}/zenoh/tls/router-cert.pem"
install -m 600 "$BUNDLE_DIR/efdi/${PARTNER_NAMESPACE}-key.pem" "${POD_STATE_DIR}/zenoh/tls/router-key.pem"
# The Docker router runs as uid/gid 10001 (efdi-zenoh-router image): group-readable for it, nobody else.
# Only root may give a file to a group its owner is not in, and this script also runs as a normal user.
{ chgrp 10001 "${POD_STATE_DIR}/zenoh/tls/router-key.pem" 2>/dev/null || sudo chgrp 10001 "${POD_STATE_DIR}/zenoh/tls/router-key.pem"; } \
    && chmod 640 "${POD_STATE_DIR}/zenoh/tls/router-key.pem" \
    || err "The router (group 10001) cannot read its key ${POD_STATE_DIR}/zenoh/tls/router-key.pem: give the file to that group as root, then re-run."
install -m 644 "$BUNDLE_DIR/efdi/efdi-ca-root.pem" "${POD_STATE_DIR}/zenoh/tls/ca-root.pem"
fi

DATA_TOPIC_ROOT="${NAMESPACE_PREFIX}/${PARTNER_NAMESPACE}"
# The inbound namespace is authorized by the parent's signed delegation
# grant (${POD_STATE_DIR}/pki/delegation.json, written by
# scripts/pki/enroll-router.sh) — its `subscribe` scope is the exact
# key-expression prefix the parent's cert/CSR exchange bound this router
# to receive. Cert-issued, not guessed.
DELEGATION_FILE="${POD_STATE_DIR}/pki/delegation.json"
INBOUND_NAMESPACE=""
if [ -f "$DELEGATION_FILE" ]; then
    INBOUND_NAMESPACE=$(python3 -c '
import json, sys
with open(sys.argv[1]) as f:
    envelope = json.load(f)
subscribe = envelope.get("payload", {}).get("subscribe", [])
if len(subscribe) == 1:
    print(subscribe[0].removesuffix("/**"))
' "$DELEGATION_FILE" 2>/dev/null) || true
fi
if [ -n "$INBOUND_NAMESPACE" ]; then
    ok "Inbound namespace granted by delegation: ${INBOUND_NAMESPACE}"
elif [ "$EDGE_MODE" != gateway ]; then
    INBOUND_NAMESPACE="${DATA_TOPIC_ROOT}"
else
    warn "Delegation grant has no single inbound 'subscribe' scope — defaulting INBOUND_NAMESPACE to this router's own data root (${DATA_TOPIC_ROOT}). Confirm with the parent fabric admin if bidirectional push is expected."
    INBOUND_NAMESPACE="${DATA_TOPIC_ROOT}"
fi
ZENOH_CONNECT_ENDPOINTS="${ZENOH_FABRIC_ENDPOINT:+\"${ZENOH_FABRIC_ENDPOINT// /\",\"}\"}"      # checked above: no quote and one space between two
ZENOH_CONNECT_ENDPOINTS="[$ZENOH_CONNECT_ENDPOINTS]"
ZENOH_PLUGINS_LOADING_ENABLED="true"
export ZENOH_CONNECT_ENDPOINTS PARTNER_NAMESPACE INBOUND_NAMESPACE NAMESPACE_PREFIX DATA_TOPIC_ROOT
export ZENOH_PLUGINS_LOADING_ENABLED
STANDALONE_RULE=""
[ "$EDGE_MODE" != standalone ] || STANDALONE_RULE=', "no-data-from-above"'
export STANDALONE_RULE
# Docker mounts the TLS directory at /etc/zenoh/tls; the native zenohd reads it where it is.
_ZENOH_TLS_DIR="/etc/zenoh/tls"
[ "$(zenoh_mode)" = native ] && _ZENOH_TLS_DIR="${POD_STATE_DIR}/zenoh/tls"
export LISTEN_CERT_PEM="${_ZENOH_TLS_DIR}/router-cert.pem"
export LISTEN_KEY_PEM="${_ZENOH_TLS_DIR}/router-key.pem"
export CONNECT_CERT_PEM="${_ZENOH_TLS_DIR}/router-cert.pem"
export CONNECT_KEY_PEM="${_ZENOH_TLS_DIR}/router-key.pem"
export CA_ROOTS_PEM="${_ZENOH_TLS_DIR}/ca-root.pem"
if [ -d "${POD_STATE_DIR}/zenoh/config.json5" ]; then
    rmdir "${POD_STATE_DIR}/zenoh/config.json5" 2>/dev/null || true
fi
envsubst < "$SCRIPT_DIR/examples/zenoh-router.json5.tmpl" > "${POD_STATE_DIR}/zenoh/config.json5"
# Without a certificate there is nothing to listen with: only the port inside this machine stays.
[ -n "$ZENOH_FABRIC_ENDPOINT" ] || sed -i 's#"tls/0\.0\.0\.0:[0-9]*", ##' "${POD_STATE_DIR}/zenoh/config.json5"
# Optional edge-to-edge mesh (EDGE_MESH_PEERS / EDGE_MESH_KEYS in compose/.env; dormant when empty): scripts/mesh_config.py.
python3 "$SCRIPT_DIR/scripts/mesh_config.py" "${POD_STATE_DIR}/zenoh/config.json5" \
    --peers "$(env_value EDGE_MESH_PEERS)" --keys "$(env_value EDGE_MESH_KEYS)" --state "${POD_STATE_DIR}/mesh.json" --upstream "$(env_value EDGE_MESH_UPSTREAM)" >/dev/null \
    || [ $? -eq 10 ] || warn "Edge mesh settings were not applied (see scripts/mesh_config.py)"
ok "Zenoh config written: ${POD_STATE_DIR}/zenoh/config.json5 (${ZENOH_FABRIC_ENDPOINT:+mTLS, connects to }${ZENOH_FABRIC_ENDPOINT:-this machine only})"
# Small OS journal (little RAM, flash): scripts/install-journald-cap.sh, EFDI_JOURNAL_MAX / EFDI_JOURNAL_RUNTIME_MAX in compose/.env.
"$SCRIPT_DIR/scripts/install-journald-cap.sh" || warn "journal cap not set (see scripts/install-journald-cap.sh)"
# CRL check (EFDI_CRL_MIRRORS in compose/.env; off while it is empty): the first fetch now, then revocation_list while a CRL file exists
# (zenohd does not start when the file it names is missing). update.sh repeats both for routers installed before this.
if [ -n "${EFDI_CRL_MIRRORS:-}$(env_value EFDI_CRL_MIRRORS)" ]; then
    "$SCRIPT_DIR/scripts/install-crl-fetch.sh" || warn "CRL fetch not installed (see scripts/install-crl-fetch.sh)"
fi
python3 "$SCRIPT_DIR/scripts/crl_config.py" "${POD_STATE_DIR}/zenoh/config.json5" >/dev/null \
    || [ $? -eq 10 ] || warn "revocation_list not set in the router config (see scripts/crl_config.py)"
section_done

# ── Summary ────────────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}── Summary ──────────────────────────────────────────────────────────${NC}"
echo "  PARTNER_NAMESPACE : $PARTNER_NAMESPACE"
echo "  POD_STATE_DIR     : $POD_STATE_DIR"
echo "  ZENOH_ENDPOINT    : $ZENOH_LOCAL_ENDPOINT"
echo "  Mode              : $EDGE_MODE"
echo "  Sends to          : ${ZENOH_FABRIC_ENDPOINT:-nowhere, the data stays on this machine}"
[ -z "$GATEWAY_WEBUI_URL" ] || echo "  Gateway           : $GATEWAY_WEBUI_URL"
echo "  Sensor ports (UDP): $UDP_INGRESS_PORT"
echo "  Ports in here     : ${EDGE_LOCAL_PORTS:-none}"
echo ""
if [ "${EFDI_INSTALL_YES:-0}" = 1 ]; then _CONFIRM=Y; else read -rp "$(echo -e "  ${BOLD}Proceed?${NC} [Y/n]: ")" _CONFIRM; fi
[[ "${_CONFIRM:-Y}" =~ ^[Yy] ]] || { echo "Aborted."; exit 0; }

mkdir -p "$POD_STATE_DIR"
printf '%s\n' "${NAMESPACE_PREFIX}" > "${POD_STATE_DIR}/namespace-prefix"
printf '%s\n' "${NAMESPACE_PREFIX}" > "${POD_STATE_DIR}/data-topic-prefix"

# ── Write compose/.env ─────────────────────────────────────────────────────────
section "Writing compose/.env"

# The approval of the gateway (its first command, see edge_udp_ingress_bridge.py) was for the name before.
[ "$(env_value NAMESPACE_PREFIX)/$(env_value PARTNER_NAMESPACE)" = "$NAMESPACE_PREFIX/$PARTNER_NAMESPACE" ] || rm -f "$POD_STATE_DIR/edge-control.counter"

EXTRA_LINES=""
UDP_INGRESS_DISPATCH="$(env_value UDP_INGRESS_DISPATCH)"; UDP_INGRESS_DISPATCH="${UDP_INGRESS_DISPATCH:-asterix,cot,nvg,json}"
# Settings of the HTTP control agent that routers had until 22 December 2026, two of them secrets: taken out of an old compose/.env. Same line in update.sh.
RETIRED_KEYS="EFDI_CONTROL_BIND|EFDI_CONTROL_PORT|EFDI_CONTROL_URL|EFDI_CONTROL_TOKEN|EFDI_SHELL_CONTROL_HOST|EFDI_SHELL_CONTROL_PORT|ZENOH_ADMIN_SECRET_KEY"
if [ -f "$ENV_FILE" ]; then
    MANAGED_KEYS="EDGE_MODE|EDGE_LOCAL_PORTS|POD_STATE_DIR|PARTNER_NAMESPACE|NAMESPACE_PREFIX|DATA_NAMESPACE_PREFIX|POD_ID"
    MANAGED_KEYS+="|BUNDLE_DIR|EFDI_CERT_DIR|GATEWAY_WEBUI_URL"
    MANAGED_KEYS+="|ZENOH_LOCAL_ENDPOINT|ZENOH_LISTEN_PORT|ZENOH_LOCAL_TCP_PORT|ZENOH_LOG|ZENOH_FABRIC_ENDPOINT|EDGE_MESH_NET"
    MANAGED_KEYS+="|$RETIRED_KEYS"
    MANAGED_KEYS+="|UDP_INGRESS_PORT|UDP_INGRESS_DISPATCH|UDP_INGRESS_BIND|UDP_INGRESS_ALLOW_SOURCE|UDP_INGRESS_MULTICAST_GROUP|UDP_INGRESS_MULTICAST_INTERFACE|EFDI_STEP_CA_URL|EFDI_STEP_RENEW_ROOT_PATH|EFDI_RENEW_URLS"
    EXTRA_LINES=$(grep -Ev "^(#|[[:space:]]*$)" "$ENV_FILE" 2>/dev/null \
                  | grep -Ev "^(${MANAGED_KEYS})=" || true)
fi

{
    echo "# EFDI-Edge compose/.env — written by install.sh on $(date -u '+%Y-%m-%d %H:%M UTC')"
    echo "# DO NOT commit to version control."
    echo ""
    echo "# ── Router identity ───────────────────────────────────────────────────"
    echo "EDGE_MODE=${EDGE_MODE}"
    echo "POD_STATE_DIR=${POD_STATE_DIR}"
    echo "PARTNER_NAMESPACE=${PARTNER_NAMESPACE}"
    echo "NAMESPACE_PREFIX=${NAMESPACE_PREFIX}"
    echo "DATA_NAMESPACE_PREFIX=${NAMESPACE_PREFIX}"
    echo ""
    echo "# ── Certificates ──────────────────────────────────────────────────────"
    echo "BUNDLE_DIR=${BUNDLE_DIR}"
    echo "EFDI_CERT_DIR=${BUNDLE_DIR}/efdi"
    echo "GATEWAY_WEBUI_URL=${GATEWAY_WEBUI_URL}"      # update.sh fetches the Forgejo read credential from here (compose/control/fetch_deploy_credentials.py)
    echo ""
    echo "# ── Zenoh ─────────────────────────────────────────────────────────────"
    echo "ZENOH_LOCAL_ENDPOINT=${ZENOH_LOCAL_ENDPOINT}"
    echo "ZENOH_FABRIC_ENDPOINT=${ZENOH_FABRIC_ENDPOINT}"
    echo "ZENOH_LISTEN_PORT=${ZENOH_LISTEN_PORT}"
    echo "ZENOH_LOCAL_TCP_PORT=${ZENOH_LOCAL_TCP_PORT}"
    [ -z "$EDGE_MESH_NET" ] || echo "EDGE_MESH_NET=${EDGE_MESH_NET}"
    echo "ZENOH_LOG=info"
    echo ""
    echo "# ── Data ports (edge-udp-ingress): everything goes into Zenoh unchanged ─"
    # Certificates from the step-ca renew themselves: cert-renewer needs the CA's address and root (kept from an earlier install).
    EFDI_STEP_CA_URL="${EFDI_STEP_CA_URL:-$(env_value EFDI_STEP_CA_URL)}"
    EFDI_STEP_RENEW_ROOT_PATH="${EFDI_STEP_RENEW_ROOT_PATH:-$(env_value EFDI_STEP_RENEW_ROOT_PATH)}"
    if [ -n "$EFDI_STEP_CA_URL" ]; then
        echo "EFDI_STEP_CA_URL=${EFDI_STEP_CA_URL}"
        echo "EFDI_STEP_RENEW_ROOT_PATH=${EFDI_STEP_RENEW_ROOT_PATH:-$_PRE/efdi-ca-root.pem}"
    fi
    EFDI_RENEW_URLS="${EFDI_RENEW_URLS:-$(env_value EFDI_RENEW_URLS)}"
    [ -z "$EFDI_RENEW_URLS" ] || echo "EFDI_RENEW_URLS=${EFDI_RENEW_URLS}"
    echo "UDP_INGRESS_PORT=${UDP_INGRESS_PORT}"
    echo "UDP_INGRESS_BIND=${UDP_INGRESS_BIND:-}"
    echo "UDP_INGRESS_ALLOW_SOURCE=${UDP_INGRESS_ALLOW_SOURCE:-}"
    echo "UDP_INGRESS_DISPATCH=${UDP_INGRESS_DISPATCH}"
    if [ -n "$UDP_INGRESS_MULTICAST_GROUP" ]; then
        echo "UDP_INGRESS_MULTICAST_GROUP=${UDP_INGRESS_MULTICAST_GROUP}"
        echo "UDP_INGRESS_MULTICAST_INTERFACE=${UDP_INGRESS_MULTICAST_INTERFACE:-0.0.0.0}"
    fi
    echo "EDGE_LOCAL_PORTS=${EDGE_LOCAL_PORTS}"
    echo ""
    if [ -n "$EXTRA_LINES" ]; then
        echo ""
        echo "# ── Preserved from prior .env ────────────────────────────────────────"
        echo "$EXTRA_LINES"
    fi
} > "$ENV_FILE"
chmod 600 "$ENV_FILE"
ok "compose/.env written (mode 600)"
# A machine with the EFDI firewall (bootstrap.sh, Ansible) drops what is not named there: the ports chosen above are added, no rule is taken away.
if [ -f /etc/efdi/firewall.nft ] && [ "$UDP_INGRESS_PORT" != none ]; then
    _open=()
    IFS=, read -ra _ports <<<"$UDP_INGRESS_PORT"
    for _port in "${_ports[@]}"; do _open+=("udp/${_port}@${UDP_INGRESS_ALLOW_SOURCE}"); done
    sudo "$PYTHON" -I "$SCRIPT_DIR/scripts/firewall.py" --add "${_open[@]}" || warn "The firewall does not let these ports in yet: see the message above."
fi
section_done

# ── Python venv ────────────────────────────────────────────────────────────────
section "Python virtual environment"
if [ ! -x "$VENV/bin/pip" ]; then
    info "Creating venv at $VENV…"
    "$PYTHON" -m venv "$VENV"
fi
info "Synchronizing Python runtime dependencies…"
pip_dep_args "$SCRIPT_DIR" "$SCRIPT_DIR/compose/requirements.txt"
"$VENV/bin/pip" install --quiet --disable-pip-version-check "${PIP_DEP_ARGS[@]}"
ok "Venv ready from compose/requirements.lock when present (hash-checked), else requirements.txt"
section_done

# ── Infrastructure ────────────────────────────────────────────────────────────
section "EFDI-Edge infrastructure"
info "Starting Zenoh router…"
zenoh_up || {
    dump_service_logs
    err "Zenoh router startup failed — see logs above."
}

"$SCRIPT_DIR/scripts/stop.sh" edge-udp-ingress >/dev/null      # one that runs still holds the ports of before
EFDI_NONINTERACTIVE=1 "$SCRIPT_DIR/scripts/start.sh" --restore
ok "Router and control-plane processes started"

# The control-plane processes are plain background processes, not containers: without a boot hook a reboot (power cut, the fleet
# "reboot" command) brings back only the Docker router and leaves the router unmanaged and its data path closed. On a systemd host a
# oneshot unit runs start.sh --restore at boot (it skips what already runs) and stop.sh native at shutdown.
if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
    _unit=/etc/systemd/system/efdi-edge.service
    sudo tee "$_unit" >/dev/null <<UNIT
[Unit]
Description=EFDI-Edge router control plane
After=network-online.target docker.service
Wants=network-online.target docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
User=$(id -un)
WorkingDirectory=$SCRIPT_DIR
Environment=EFDI_NONINTERACTIVE=1
ExecStart=$SCRIPT_DIR/scripts/start.sh --restore
ExecStop=$SCRIPT_DIR/scripts/stop.sh native
TimeoutStartSec=300

[Install]
WantedBy=multi-user.target
UNIT
    sudo systemctl daemon-reload && sudo systemctl enable efdi-edge.service >/dev/null 2>&1 \
        && ok "Starts at boot (efdi-edge.service)" || warn "Could not enable efdi-edge.service: start it by hand after a reboot (scripts/start.sh --restore)"
else
    warn "No systemd here: start the router after a reboot with scripts/start.sh --restore (a RutOS init script is not installed by this script)"
fi
section_done

# Debian lets everything in. Rules from bootstrap.sh or the Ansible playbook stay: they also know the networks of the administrators.
if [ "$DISTRO_ID" = debian ]; then
    _firewall=(sudo python3 -I "$SCRIPT_DIR/scripts/firewall.py" --settings "$ENV_FILE")
    if [ -e "${EFDI_FIREWALL_RULES:-/etc/efdi/firewall.nft}" ]; then
        info "This machine already has the EFDI firewall. After a change of ports: ${_firewall[*]}"
    elif { command -v nft >/dev/null || sudo apt-get install -y -qq nftables >/dev/null; } && "${_firewall[@]}"; then
        ok "Firewall: only SSH and the ports of this router come in"
    else
        warn "The firewall is not set: everything can reach this machine. Fix what is named above, then: ${_firewall[*]}"
    fi
fi

# ── Done ──────────────────────────────────────────────────────────────────────
echo -e "\n${GREEN}${_SECTION_RULE}${NC}"
echo -e "${GREEN}${BOLD}  EFDI-EDGE ROUTER INSTALLATION COMPLETED SUCCESSFULLY${NC}"
echo -e "${GREEN}${_SECTION_RULE}${NC}"
echo ""
echo "  Start   : ./start.sh"
echo "  Stop    : ./stop.sh"
echo "  Logs    : tail -f ${POD_STATE_DIR}/logs/<service>.log"
echo "  Config  : $ENV_FILE"
echo ""
if [ "$EDGE_MODE" != standalone ]; then
    echo "  This router has no local WebUI: manage it from the gateway."
else
    echo "  Read the data on this machine: any Zenoh client on $ZENOH_LOCAL_ENDPOINT, keys $DATA_TOPIC_ROOT/**"
fi
echo "  Change the ports or the mode: run this installer again."
echo ""
