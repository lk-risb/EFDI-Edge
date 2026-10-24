#!/bin/sh
# Forgejo variant of edge-setup.sh: clones and downloads from the private Forgejo instead of GitHub (the GitHub original is kept unchanged).
# edge-setup.sh — the first step on any machine that is to become an EFDI-Edge router. Plain sh, so it runs on RutOS/OpenWrt, Alpine,
# Debian and the rest (curl -fsSL <raw url>/scripts/edge-setup-private.sh | sh also works: questions are read from the terminal).
#
# It asks four things first, offering what it detected, because the next steps differ:
#   1. the CPU: x86 (amd64) or ARM 64-bit. The pod image and zenohd are built for the CPU they run on, so this must be what the machine is.
#   2. where this is running:
#        hardware  a Linux machine or VM of its own (systemd, can run Docker): hands over to scripts/install-private.sh
#        container inside a Docker container, such as the EFDI-Edge pod: Zenoh runs natively, NetBird is on the host, /home/efdi must be
#                  a volume; hands over to scripts/install-private.sh
#        router    a router OS (Teltonika RutOS, OpenWrt) with opkg or apk and no bash: sets up Docker's data directory, builds the pod
#                  image and starts the pod, then you install inside the pod
#   3. the package manager (opkg, apk, apt, dnf, pacman, zypper), for the commands that follow.
#   4. what the machine is for:
#        zenoh  an edge router that feeds Zenoh (the EFDI-Edge pod, the default; everything above applies)
#        vpn    a VPN-to-VPN bridge between the router's NetBird and an IPsec VPN to another site; no Zenoh, no pod: hands over to
#               scripts/router/vpn-bridge-private.sh (needs Docker on the machine itself, not inside a container)
#
# Answers can be given in the environment for unattended use: EFDI_SETUP_ARCH=x86|arm64  EFDI_SETUP_ENV=hardware|container|router
# EFDI_SETUP_PM=<name>  EFDI_SETUP_ROLE=zenoh|vpn  EFDI_SETUP_YES=1 (accept every confirmation)  EFDI_SETUP_DRY_RUN=1 (print what would be done, change nothing).
set -eu

FORGEJO_BASE="${EFDI_FORGEJO_BASE:-https://git.example.org/user}"   # the private Forgejo; a private repository needs a login (see EFDI_FORGEJO_TOKEN_FILE where used)
RAW_URL="${EFDI_EDGE_RAW_URL:-$FORGEJO_BASE/EFDI-Edge/raw/branch/main}"
download() {   # download <url> <file>; a private repository needs EFDI_FORGEJO_TOKEN_FILE, a file holding an access token (read-only scope is enough)
    if [ -n "${EFDI_FORGEJO_TOKEN_FILE:-}" ]; then
        [ -r "$EFDI_FORGEJO_TOKEN_FILE" ] || die "cannot read $EFDI_FORGEJO_TOKEN_FILE"
        command -v curl >/dev/null 2>&1 || die "a token file needs curl (wget cannot read headers from a file)"
        _h="$(mktemp)"; chmod 600 "$_h"; printf 'Authorization: token %s\n' "$(cat "$EFDI_FORGEJO_TOKEN_FILE")" > "$_h"
        curl -fsSL -H "@$_h" -o "$2" "$1"; _rc=$?; rm -f "$_h"; return $_rc
    elif command -v wget >/dev/null 2>&1; then wget -qO "$2" "$1"
    elif command -v curl >/dev/null 2>&1; then curl -fsSL -o "$2" "$1"
    else die "neither wget nor curl is available to download $1"; fi
}
DRY="${EFDI_SETUP_DRY_RUN:-0}"
YES="${EFDI_SETUP_YES:-0}"
MIN_DOCKER_FREE_MB="${EFDI_SETUP_MIN_FREE_MB:-2048}"
SELF_DIR="$(cd "$(dirname "$0")" 2>/dev/null && pwd || echo "")"
REPO=""
[ -n "$SELF_DIR" ] && [ -f "$SELF_DIR/../docker/pod/Dockerfile" ] && REPO="$(cd "$SELF_DIR/.." && pwd)"

say() { printf '%s\n' "$*"; }
die() { printf 'edge-setup: %s\n' "$*" >&2; exit 1; }
run() { if [ "$DRY" = 1 ]; then printf '[dry run] %s\n' "$*"; else "$@"; fi; }

# ask <var> <question> <default>: the answer is read from the terminal even when the script itself comes through a pipe.
ask() {
    _var="$1"; _question="$2"; _default="$3"
    if [ "$YES" = 1 ]; then eval "$_var=\$_default"; return; fi
    printf '%s [%s]: ' "$_question" "$_default" >&2
    if [ -r /dev/tty ]; then read -r _answer < /dev/tty || _answer=""; else read -r _answer || _answer=""; fi
    eval "$_var=\${_answer:-\$_default}"
}
confirm() {   # confirm <question>: yes by default
    [ "$YES" = 1 ] && return 0
    _ok=""
    ask _ok "$1 (y/n)" "y"
    case "$_ok" in y|Y|yes) return 0 ;; *) return 1 ;; esac
}

# ---- 1. the CPU -------------------------------------------------------------------------------------------------------------------
case "$(uname -m)" in
    x86_64|amd64) detected_arch=x86 ;;
    aarch64|arm64) detected_arch=arm64 ;;
    *) detected_arch="$(uname -m)" ;;
esac
arch="${EFDI_SETUP_ARCH:-}"
if [ -z "$arch" ]; then
    ask arch "CPU: x86 (amd64) or arm64? Detected: $detected_arch" "$detected_arch"
fi
case "$arch" in x86|arm64) ;; *) die "unsupported CPU '$arch': EFDI-Edge supports x86 (amd64) and ARM 64-bit (arm64)" ;; esac
[ "$arch" = "$detected_arch" ] || die "you chose $arch but this machine is $detected_arch: the pod image and zenohd are built for the CPU they run on. Run this on the machine itself."

# ---- 2. where this runs -----------------------------------------------------------------------------------------------------------
in_container() {
    [ -f /.dockerenv ] || [ -f /run/.containerenv ] || grep -qE 'docker|containerd|kubepods|lxc' /proc/1/cgroup 2>/dev/null
}
is_router_os() {
    { command -v opkg >/dev/null 2>&1 || command -v apk >/dev/null 2>&1; } \
        && { [ -f /etc/board.json ] || command -v uci >/dev/null 2>&1; } && [ ! -d /run/systemd/system ]
}
if in_container; then detected_env=container
elif is_router_os; then detected_env=router
else detected_env=hardware; fi
env_kind="${EFDI_SETUP_ENV:-}"
if [ -z "$env_kind" ]; then
    say "Where is this running?  hardware = a Linux machine or VM of its own | container = inside a Docker container (the pod) | router = a router OS (RutOS, OpenWrt)"
    ask env_kind "Detected: $detected_env" "$detected_env"
fi
case "$env_kind" in hardware|container|router) ;; *) die "answer hardware, container or router" ;; esac

# ---- 3. the package manager -------------------------------------------------------------------------------------------------------
detected_pm=unknown
for candidate in opkg apk apt-get dnf pacman zypper; do
    if command -v "$candidate" >/dev/null 2>&1; then detected_pm="${candidate%-get}"; break; fi
done
pm="${EFDI_SETUP_PM:-}"
[ -n "$pm" ] || ask pm "Package manager (opkg, apk, apt, dnf, pacman, zypper, other). Detected: $detected_pm" "$detected_pm"

# ---- 4. what the machine is for ---------------------------------------------------------------------------------------------------
role="${EFDI_SETUP_ROLE:-}"
if [ -z "$role" ]; then
    say "What should this machine do?  zenoh = an edge router that feeds Zenoh (the EFDI-Edge pod) | vpn = a VPN-to-VPN bridge between NetBird and an IPsec VPN (no Zenoh)"
    ask role "Role" "zenoh"
fi
case "$role" in zenoh|vpn) ;; *) die "answer zenoh or vpn" ;; esac
[ "$role" = vpn ] && [ "$env_kind" = container ] && die "the VPN-to-VPN bridge runs its own containers: run this on the router or machine itself, not inside the pod"

say ""
say "CPU: $arch | running: $env_kind | package manager: $pm | role: $role"
say ""

run_vpn_bridge() {   # the VPN-to-VPN role: the bridge script does the rest (it needs only sh and Docker)
    if [ -n "$REPO" ] && [ -f "$REPO/scripts/router/vpn-bridge-private.sh" ]; then bridge_script="$REPO/scripts/router/vpn-bridge-private.sh"
    else
        bridge_script="$(mktemp)"
        download "$RAW_URL/scripts/router/vpn-bridge-private.sh" "$bridge_script"
    fi
    say "Handing over to scripts/router/vpn-bridge-private.sh"
    if [ "$DRY" = 1 ]; then say "[dry run] sh $bridge_script install"; exit 0; fi
    exec sh "$bridge_script" install
}

handover() {   # hand over to the full installer, which needs bash
    [ -n "$REPO" ] || die "scripts/install-private.sh is not next to this script: clone the repository first (git clone $FORGEJO_BASE/EFDI-Edge.git) and run scripts/edge-setup-private.sh from it"
    command -v bash >/dev/null 2>&1 || die "bash is required by the Edge scripts: install it with your package manager ($pm), then run again"
    say "Handing over to scripts/install-private.sh"
    if [ "$DRY" = 1 ]; then say "[dry run] bash $REPO/scripts/install-private.sh"; exit 0; fi
    exec bash "$REPO/scripts/install-private.sh"
}

# ---- branch: inside a container ---------------------------------------------------------------------------------------------------
if [ "$env_kind" = container ]; then
    ID=""
    if [ -f /etc/os-release ]; then
        # shellcheck source=/dev/null
        . /etc/os-release
    fi
    case "${ID:-}" in
        alpine) die "this container is Alpine (musl): the zenohd release EFDI-Edge installs is built for glibc. Use a Debian or Ubuntu based container (docker/pod/Dockerfile is one)." ;;
    esac
    if ! grep -q ' /home/efdi ' /proc/self/mountinfo 2>/dev/null && [ "$(id -u)" != 0 ]; then
        say "warning: /home/efdi is not a mounted volume. Everything the install keeps (repository, certificates, state) is lost when this container is recreated. Start it with -v <volume>:/home/efdi (scripts/router/pod-run-private.sh does)."
    fi
    ip -4 addr show "${EFDI_NETBIRD_IFACE:-wt0}" 2>/dev/null | grep -q 'inet ' \
        || say "warning: no NetBird interface '${EFDI_NETBIRD_IFACE:-wt0}' is visible: in a container NetBird runs on the host, so start the container with --network host."
    say "Inside a container Zenoh runs natively (no Docker here), and the services restart through the container's entrypoint."
    handover
fi

# ---- branch: a machine of its own -------------------------------------------------------------------------------------------------
if [ "$env_kind" = hardware ]; then
    [ "$role" = vpn ] && { command -v docker >/dev/null 2>&1 || die "Docker is not installed: install it first, the bridge runs in a container"; run_vpn_bridge; }
    command -v docker >/dev/null 2>&1 || say "Docker is not installed: scripts/install-private.sh installs it from Docker's repository on apt and dnf systems; on '$pm' install Docker yourself first."
    handover
fi

# ---- branch: a router OS (opkg or apk, no bash) -----------------------------------------------------------------------------------
command -v docker >/dev/null 2>&1 || {
    case "$pm" in
        opkg) cmd="opkg update && opkg install dockerd docker" ;;
        apk)  cmd="apk add docker && rc-update add docker && service docker start" ;;
        *)    cmd="" ;;
    esac
    [ -n "$cmd" ] || die "Docker is not installed and I do not know how to install it with '$pm'"
    say "Docker is not installed. Command (not verified on every firmware; on Teltonika the WebUI page Services -> Docker is the supported way): $cmd"
    confirm "Run it now?" || die "install Docker first, then run this again"
    run sh -c "$cmd"
}
ip -4 addr show "${EFDI_NETBIRD_IFACE:-wt0}" 2>/dev/null | grep -q 'inet ' \
    || say "warning: no NetBird interface '${EFDI_NETBIRD_IFACE:-wt0}' with an address: connect NetBird on this router first (the pod only reads its interface)."

# Docker's data directory: the router's own flash is small. If Docker keeps its data there, offer a bigger mounted disk.
root="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || true)"
[ -d "$root" ] || root=/
free_mb="$(df -Pm "$root" | awk 'NR == 2 {print $4}')"
case "$free_mb" in ''|*[!0-9]*) die "could not read the free space of $root" ;; esac
say "Docker keeps its data in $root (${free_mb} MiB free)."
if [ "$free_mb" -lt "$MIN_DOCKER_FREE_MB" ]; then
    say "That is less than ${MIN_DOCKER_FREE_MB} MiB. Mounted disks with room:"
    candidates="$(df -Pm | awk -v need="$MIN_DOCKER_FREE_MB" 'NR > 1 && $4 + 0 >= need && $1 ~ /^\/dev\// && $6 != "/" {print "  " $6 "  (" $4 " MiB free)"}')"
    [ -n "$candidates" ] || die "no mounted disk has ${MIN_DOCKER_FREE_MB} MiB free: attach or mount storage, then run again"
    say "$candidates"
    target=""
    ask target "Directory on one of them to hold Docker's data" "$(df -Pm | awk -v need="$MIN_DOCKER_FREE_MB" 'NR > 1 && $4 + 0 >= need && $1 ~ /^\/dev\// && $6 != "/" {print $6 "/docker"; exit}')"
    case "$target" in /*) ;; *) die "give an absolute path" ;; esac
    confirm "Move Docker's data directory to $target?" || die "Docker's data directory left where it is: the image build would fill it"
    run mkdir -p "$target"
    if command -v uci >/dev/null 2>&1 && uci -q get dockerd.globals >/dev/null 2>&1; then
        run uci set "dockerd.globals.data_root=$target"
        run uci commit dockerd
        run /etc/init.d/dockerd restart || true   # may print "start-stop-daemon: not found" on RutOS; the daemon is restarted anyway
    elif [ ! -e /etc/docker/daemon.json ]; then
        run mkdir -p /etc/docker
        if [ "$DRY" = 1 ]; then say "[dry run] write /etc/docker/daemon.json with data-root $target and restart Docker"; else
            printf '{\n  "data-root": "%s"\n}\n' "$target" > /etc/docker/daemon.json
            if [ -x /etc/init.d/docker ]; then /etc/init.d/docker restart; elif command -v service >/dev/null 2>&1; then service docker restart; fi
        fi
    else
        die "/etc/docker/daemon.json exists: set \"data-root\": \"$target\" in it yourself and restart Docker, then run this again"
    fi
    [ "$DRY" = 1 ] || { say "Docker now uses: $(docker info --format '{{.DockerRootDir}}')"; }
fi

# The VPN-to-VPN role needs Docker and its data directory prepared (above), then no pod: the bridge script takes over.
[ "$role" = vpn ] && run_vpn_bridge

# The pod image and the container: from a clone if there is one, else from the repository's raw files.
ctx="$(mktemp -d)"
trap 'rm -r "$ctx"' EXIT
fetch() {   # fetch <path in the repository> <file>
    if [ -n "$REPO" ] && [ -f "$REPO/$1" ]; then cp "$REPO/$1" "$2"
    else download "$RAW_URL/$1" "$2"; fi
}
if [ "$DRY" = 1 ]; then
    say "[dry run] fetch docker/pod/Dockerfile, docker/pod/entrypoint.sh and scripts/router/pod-run-private.sh (from ${REPO:-$RAW_URL})"
    say "[dry run] docker build --network host -t efdi-edge-pod:<zenoh version> <context>"
    say "[dry run] sh pod-run.sh efdi-edge-pod:<zenoh version>"
    exit 0
fi
fetch docker/pod/Dockerfile "$ctx/Dockerfile"
fetch docker/pod/entrypoint.sh "$ctx/entrypoint.sh"
fetch scripts/router/pod-run-private.sh "$ctx/pod-run.sh"
tag="efdi-edge-pod:$(grep -m1 '^ARG ZENOH_VERSION=' "$ctx/Dockerfile" | cut -d= -f2)"
say "Building $tag on this machine (a few minutes; --network host because the default Docker network cannot resolve names on routers)"
docker build --network host -t "$tag" "$ctx"
sh "$ctx/pod-run.sh" "$tag"
say ""
say "Next, inside the pod: docker exec -it efdi-edge bash   then: git clone $FORGEJO_BASE/EFDI-Edge.git && cd EFDI-Edge && scripts/edge-setup-private.sh"
