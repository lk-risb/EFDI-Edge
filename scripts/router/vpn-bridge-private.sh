#!/bin/sh
# Forgejo variant of vpn-bridge-private.sh: clones and downloads from the private Forgejo instead of GitHub (the GitHub original is kept unchanged).
# vpn-bridge-private.sh — set up the VPN-to-VPN bridge on a Docker host (a Teltonika RutOS router, or any Linux machine with Docker).
# Plain sh, so it runs on RutOS. It is the second answer of scripts/edge-setup-private.sh ("VPN-to-VPN bridge"; the first is the Zenoh edge router).
#
#   sh vpn-bridge-private.sh [install]   ask for the remote IPsec gateway, write the strongSwan config, build the image, start the container,
#                                set up the router's firewall and routes
#   sh vpn-bridge-private.sh status      tunnel state, traffic counters and a reachability test
#   sh vpn-bridge-private.sh remove      stop the container and take the routes and firewall rules out (the config in VPN_DIR is kept)
#
# What it makes: one container (efdi-vpn-bridge) running strongSwan in its own network namespace on its own Docker network
# (efdi-vpn, bridge br-vpn, 172.30.50.0/29, the container is .2). The router's other VPN (NetBird) reaches the remote networks by
# routing them to that container: NetBird on the router host is the routing peer, the container is the IPsec client. Why a container:
# on RutOS the same strongSwan in the host's network namespace completed the handshake but never carried traffic.
#
# Answers can be given in the environment for unattended use. The pre-shared key and the XAuth password are never taken from the
# environment or the command line: put them in a file (VPN_PSK_FILE, VPN_XAUTH_PASSWORD_FILE) or type them at the hidden prompt.
#   VPN_REMOTE_GW      address or name of the remote IPsec gateway (required)
#   VPN_REMOTE_NETS    comma-separated networks behind it that this side must reach (required), e.g. 10.20.0.0/16,192.168.50.0/24
#   VPN_MODE           nat (default): every mesh peer appears to the other site as the tunnel's virtual IP; the other site reaches only
#                      services published with VPN_PUBLISH.  routed: no NAT, peers keep their own addresses and the other site can reach
#                      the whole mesh range; the other site must add return routes and firewall rules (VPN_LOCAL_NETS, VPN_SNAT=0)
#   VPN_LOCAL_NETS     networks on this side the remote end may reach in routed mode (default: the NetBird network of this router)
#   VPN_IKE_VERSION    2 (default) or 1 (aggressive mode; untested here)
#   VPN_AUTH           psk (default) or cert (VPN_CERT_FILE, VPN_KEY_FILE, VPN_CA_FILE, tested only with PSK)
#   VPN_LOCAL_ID, VPN_REMOTE_ID   IKE identities (default: this host's name and %any, i.e. accept the gateway's own)
#   VPN_IKE_LIFETIME, VPN_ESP_LIFETIME   the partner's key lifetimes in seconds (phase 1, phase 2); unset = strongSwan defaults
#   VPN_XAUTH_USER     XAuth user name (IKEv1 dial-up as FortiClient does it; untested here)
#   VPN_PROPOSALS, VPN_ESP   IKE and ESP proposals (default aes256-sha256-modp2048 and aes256-sha256)
#   VPN_PUBLISH        NetBird-side services the remote end may start connections to: [tcp:|udp:]<tunnel port>=<NetBird address>:<port>,
#                      comma-separated (default: none), e.g. 8443=100.64.10.6:443 ; the remote end reaches them at the tunnel's virtual IP
#   VPN_NETBIRD_IF     the router's NetBird interface (default wt0)
#   VPN_SNAT=0         do not source-NAT: the remote side must then have a return route to the networks in VPN_LOCAL_NETS
#   VPN_DIR            where the config lives (default: next to Docker's data directory, e.g. the eMMC)
#   VPN_SUBNET         the bridge's /29 (default 172.30.50.0/29); VPN_WAN_IF the uplink for the firewall (default wan)
#   EFDI_SETUP_YES=1   accept every confirmation        EFDI_SETUP_DRY_RUN=1   print what would be done, change nothing
set -eu

FORGEJO_BASE="${EFDI_FORGEJO_BASE:-https://git.example.org/user}"   # the private Forgejo; a private repository needs a login (see EFDI_FORGEJO_TOKEN_FILE where used)
RAW_URL="${EFDI_EDGE_RAW_URL:-$FORGEJO_BASE/EFDI-Edge/raw/branch/main}"
DRY="${EFDI_SETUP_DRY_RUN:-0}"
YES="${EFDI_SETUP_YES:-0}"
NAME="${VPN_BRIDGE_NAME:-efdi-vpn-bridge}"
NET="${VPN_NET_NAME:-efdi-vpn}"
BRIDGE="${VPN_BRIDGE_IF:-br-vpn}"
SUBNET="${VPN_SUBNET:-172.30.50.0/29}"
WAN_IF="${VPN_WAN_IF:-wan}"
IMAGE="${VPN_IMAGE:-efdi-vpn-bridge:1}"
SELF_DIR="$(cd "$(dirname "$0")" 2>/dev/null && pwd || echo "")"
REPO=""
[ -n "$SELF_DIR" ] && [ -f "$SELF_DIR/../../docker/vpn-bridge/Dockerfile" ] && REPO="$(cd "$SELF_DIR/../.." && pwd)"

say() { printf '%s\n' "$*"; }
die() { printf 'vpn-bridge: %s\n' "$*" >&2; exit 1; }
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
run() { if [ "$DRY" = 1 ]; then printf '[dry run] %s\n' "$*"; else "$@"; fi; }
ask() {   # ask <var> <question> [default]
    _var="$1"; _q="$2"; _d="${3:-}"
    eval "_cur=\${$_var:-}"
    if [ -n "$_cur" ]; then return; fi
    if [ "$YES" = 1 ] && [ -n "$_d" ]; then eval "$_var=\$_d"; return; fi
    if [ -n "$_d" ]; then printf '%s [%s]: ' "$_q" "$_d" >&2; else printf '%s: ' "$_q" >&2; fi
    if [ -r /dev/tty ]; then read -r _a < /dev/tty || _a=""; else read -r _a || _a=""; fi
    [ -n "${_a:-$_d}" ] || die "$_q is required"
    eval "$_var=\${_a:-\$_d}"
}
ask_secret() {   # ask_secret <var> <question>: hidden input
    _var="$1"; _q="$2"
    printf '%s (hidden): ' "$_q" >&2
    if [ -r /dev/tty ]; then
        stty -echo < /dev/tty 2>/dev/null || true
        read -r _s < /dev/tty || _s=""
        stty echo < /dev/tty 2>/dev/null || true
    else read -r _s || _s=""; fi
    printf '\n' >&2
    [ -n "$_s" ] || die "$_q is required"
    eval "$_var=\$_s"
}
confirm() { [ "$YES" = 1 ] && return 0; _o=""; ask _o "$1 (y/n)" "y"; case "$_o" in y|Y|yes) return 0 ;; *) return 1 ;; esac; }

command -v docker >/dev/null 2>&1 || die "Docker is not installed (on Teltonika: Services -> Docker, or opkg install dockerd docker)"
is_rutos() { command -v uci >/dev/null 2>&1 && [ -f /etc/board.json ]; }

# The gateway address inside the bridge network: the network's first host address is Docker's gateway (.1), the container is .2.
net_base="${SUBNET%/*}"; net_prefix="${net_base%.*}"; net_last="${net_base##*.}"
HOST_IP="$net_prefix.$((net_last + 1))"
CONTAINER_IP="$net_prefix.$((net_last + 2))"
docker_root="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || true)"
default_dir="$(dirname "${docker_root%/}")/vpn-bridge"
[ "$default_dir" = "/vpn-bridge" ] && default_dir="/opt/efdi-vpn-bridge"
VPN_DIR="${VPN_DIR:-$default_dir}"
ROUTES_SCRIPT="$VPN_DIR/vpn-bridge-routes.sh"
INIT_SCRIPT=/etc/init.d/efdi-vpn-bridge-routes

cmd="${1:-install}"

# ------------------------------------------------------------------------------------------------------------------------------------
if [ "$cmd" = status ]; then
    docker inspect "$NAME" >/dev/null 2>&1 || die "the container $NAME does not exist: run 'sh vpn-bridge-private.sh install'"
    say "container: $(docker inspect -f '{{.State.Status}} (health: {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}})' "$NAME")"
    docker exec "$NAME" swanctl --list-sas 2>&1 | grep -E 'ESTABLISHED|CONNECTING|INSTALLED|local |remote |bytes' || say "no security association"
    if [ -f "$VPN_DIR/bridge.env" ]; then
        # shellcheck source=/dev/null
        . "$VPN_DIR/bridge.env"
        for n in $(echo "$VPN_REMOTE_NETS" | tr ',' ' '); do
            say "route to $n: $(ip route get "${n%/*}" 2>/dev/null | head -1)"
        done
    fi
    exit 0
fi

# ------------------------------------------------------------------------------------------------------------------------------------
if [ "$cmd" = remove ]; then
    confirm "Stop $NAME and remove its routes and firewall rules? (the config in $VPN_DIR is kept)" || die "left as it is"
    if [ -x "$INIT_SCRIPT" ]; then run "$INIT_SCRIPT" stop || true; run "$INIT_SCRIPT" disable || true; run rm -f "$INIT_SCRIPT"; fi
    if [ -f "$VPN_DIR/bridge.env" ]; then
        # shellcheck source=/dev/null
        . "$VPN_DIR/bridge.env"
        for n in $(echo "$VPN_REMOTE_NETS" | tr ',' ' '); do run ip route del "$n" via "$CONTAINER_IP" dev "$BRIDGE" 2>/dev/null || true; done
    fi
    run docker rm -f "$NAME" >/dev/null 2>&1 || true
    run docker network rm "$NET" >/dev/null 2>&1 || true
    if is_rutos; then
        run iptables -D DOCKER-USER -i "$WAN_IF" -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT 2>/dev/null || true
        say "The firewall zone/forwarding entries made for Docker stay (other containers may use them): see 'uci show firewall.docker'."
    fi
    say "Removed. The config is still in $VPN_DIR."
    exit 0
fi

[ "$cmd" = install ] || die "usage: vpn-bridge-private.sh [install|status|remove]"

# ---- 1. the questions --------------------------------------------------------------------------------------------------------------
say "VPN-to-VPN bridge: this router will carry traffic between the VPN it already has (NetBird) and an IPsec VPN to another site."
ask VPN_REMOTE_GW "Remote IPsec gateway (address or name)"
ask VPN_REMOTE_NETS "Networks behind it to reach, comma-separated (CIDR)"
# A remote network that overlaps what the host already reaches (a default route, NetBird, the LAN) would reroute that traffic into the
# tunnel and can cut the management path: refuse it here rather than find out on a router that is far away.
for _n in $(echo "$VPN_REMOTE_NETS" | tr ',' ' '); do
    case "$_n" in */*) ;; *) die "remote network '$_n' is not CIDR (address/prefix)" ;; esac
    [ "${_n#*/}" -ge 8 ] 2>/dev/null || die "remote network $_n is too broad (prefix below /8): it would capture the router's own traffic"
    _dev="$(ip route get "${_n%/*}" 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -1)"
    case "$_dev" in
        wt0|wt-*|br-lan|lan*|docker0|br-vpn) die "remote network $_n is already reached through $_dev here: it overlaps a network the router uses. Ask the partner for a different range, or use NAT on their side" ;;
    esac
done
ask VPN_IKE_VERSION "IKE version (2, or 1 for aggressive mode)" "2"
ask VPN_AUTH "Authentication: psk or cert" "psk"
host_name="$(uname -n 2>/dev/null || echo edge)"
ask VPN_LOCAL_ID "Local IKE identity" "$host_name"
ask VPN_REMOTE_ID "Remote IKE identity (%any = accept whatever the gateway presents; a FortiClient profile leaves it optional)" "%any"
VPN_LOCAL_NETS="${VPN_LOCAL_NETS:-}"
VPN_NETBIRD_IF="${VPN_NETBIRD_IF:-wt0}"
# nat or routed. Setting VPN_LOCAL_NETS or VPN_SNAT=0 means routed.
if [ -z "${VPN_MODE:-}" ]; then
    if [ -n "$VPN_LOCAL_NETS" ] || [ "${VPN_SNAT:-1}" = 0 ]; then VPN_MODE=routed
    else
        say "Link mode: nat = the other site sees every mesh peer as one address and reaches only services you publish; routed = peers keep their own addresses and the other site reaches the whole mesh range (it must add return routes and firewall rules)."
        ask VPN_MODE "Link mode (nat or routed)" "nat"
    fi
fi
case "$VPN_MODE" in nat|routed) ;; *) die "link mode must be nat or routed" ;; esac
if [ "$VPN_MODE" = routed ]; then
    VPN_SNAT=0
    if [ -z "$VPN_LOCAL_NETS" ]; then
        # the mesh range of this router: its NetBird interface address with the prefix widened to the network (/8, /16 or /24 only)
        nb="$(ip -4 -o addr show "$VPN_NETBIRD_IF" 2>/dev/null | awk '{print $4; exit}')"
        case "$nb" in
            *.*.*.*/8)  detected="${nb%%.*}.0.0.0/8" ;;
            *.*.*.*/16) _a="${nb%.*}"; detected="${_a%.*}.0.0/16" ;;
            *.*.*.*/24) detected="${nb%.*}.0/24" ;;
            *) detected="" ;;
        esac
        ask VPN_LOCAL_NETS "Mesh networks the other site may reach (CIDR, comma-separated)" "$detected"
    fi
else
    VPN_LOCAL_NETS=""
fi
if [ -z "${VPN_PUBLISH+x}" ]; then
    ask _publish "NetBird services the remote site may reach, [tcp:|udp:]port=address:port, comma-separated (none = outbound only)" "none"
    [ "$_publish" = none ] && _publish=""
    VPN_PUBLISH="$_publish"
fi
VPN_PROPOSALS="${VPN_PROPOSALS:-aes256-sha256-modp2048}"
VPN_ESP="${VPN_ESP:-aes256-sha256}"
VPN_IKE_LIFETIME="${VPN_IKE_LIFETIME:-}"       # seconds: the partner's phase 1 key life (strongSwan rekeys at that age); empty = strongSwan default
VPN_ESP_LIFETIME="${VPN_ESP_LIFETIME:-}"       # seconds: the partner's phase 2 key life; empty = strongSwan default
case "$VPN_IKE_LIFETIME$VPN_ESP_LIFETIME" in *[!0-9]*) die "lifetimes are whole seconds" ;; esac
VPN_XAUTH_USER="${VPN_XAUTH_USER:-}"
case "$VPN_IKE_VERSION" in 1|2) ;; *) die "IKE version must be 1 or 2" ;; esac
case "$VPN_AUTH" in psk|cert) ;; *) die "authentication must be psk or cert" ;; esac
case "$VPN_REMOTE_GW" in *[!A-Za-z0-9._:-]*) die "the gateway may contain only letters, digits and . _ : -" ;; esac
case "$VPN_LOCAL_ID$VPN_REMOTE_ID" in *[!A-Za-z0-9._@:=,%-]*) die "identities may contain only letters, digits and . _ @ : = , % -" ;; esac
for n in $(echo "$VPN_REMOTE_NETS,$VPN_LOCAL_NETS" | tr ',' ' '); do
    case "$n" in *[!0-9./]*) die "'$n' is not a network in CIDR form" ;; esac
done
for e in $(echo "$VPN_PUBLISH" | tr ',' ' '); do
    case "$e" in tcp:*|udp:*) e="${e#*:}" ;; esac
    case "$e" in
        [0-9]*=[0-9]*.[0-9]*.[0-9]*.[0-9]*:[0-9]*) ;;
        *) die "'$e' is not <port>=<address>:<port> (for example 8443=100.64.10.6:443)" ;;
    esac
    case "$e" in *[!0-9.:=]*) die "'$e' is not <port>=<address>:<port>" ;; esac
done
[ "$VPN_IKE_VERSION" = 1 ] && say "warning: IKEv1 and XAuth are generated but have not been tested against a real FortiGate yet."

if [ "$VPN_AUTH" = psk ]; then
    if [ -n "${VPN_PSK_FILE:-}" ]; then [ -r "$VPN_PSK_FILE" ] || die "cannot read $VPN_PSK_FILE"; VPN_PSK="$(cat "$VPN_PSK_FILE")"
    else ask_secret VPN_PSK "Pre-shared key"; fi
fi
if [ -n "$VPN_XAUTH_USER" ]; then
    if [ -n "${VPN_XAUTH_PASSWORD_FILE:-}" ]; then [ -r "$VPN_XAUTH_PASSWORD_FILE" ] || die "cannot read $VPN_XAUTH_PASSWORD_FILE"; VPN_XAUTH_PASSWORD="$(cat "$VPN_XAUTH_PASSWORD_FILE")"
    else ask_secret VPN_XAUTH_PASSWORD "XAuth password for $VPN_XAUTH_USER"; fi
fi

# ---- 2. the config -----------------------------------------------------------------------------------------------------------------
say "Config directory: $VPN_DIR"
if [ "$DRY" = 1 ]; then
    say "[dry run] write $VPN_DIR/swanctl.conf, secrets.conf (mode 600) and bridge.env"
else
    mkdir -p "$VPN_DIR"; chmod 700 "$VPN_DIR"
    local_ts="dynamic"; [ -n "$VPN_LOCAL_NETS" ] && local_ts="$VPN_LOCAL_NETS"
    {
        echo "connections {"
        echo "  bridge {"
        echo "    version = $VPN_IKE_VERSION"
        echo "    remote_addrs = $VPN_REMOTE_GW"
        [ -z "$VPN_LOCAL_NETS" ] && echo "    vips = 0.0.0.0"
        [ "$VPN_IKE_VERSION" = 1 ] && echo "    aggressive = yes"
        echo "    proposals = $VPN_PROPOSALS"
        [ -n "$VPN_IKE_LIFETIME" ] && echo "    rekey_time = ${VPN_IKE_LIFETIME}s"
        echo "    dpd_delay = 10s"
        echo "    local {"
        if [ "$VPN_AUTH" = psk ]; then echo "      auth = psk"; else echo "      auth = pubkey"; echo "      certs = bridge.pem"; fi
        echo "      id = $VPN_LOCAL_ID"
        echo "    }"
        if [ -n "$VPN_XAUTH_USER" ]; then
            echo "    local-xauth {"; echo "      auth = xauth"; echo "      xauth_id = $VPN_XAUTH_USER"; echo "    }"
        fi
        echo "    remote {"
        if [ "$VPN_AUTH" = psk ]; then echo "      auth = psk"; else echo "      auth = pubkey"; fi
        echo "      id = $VPN_REMOTE_ID"
        echo "    }"
        echo "    children {"
        echo "      bridge {"
        echo "        local_ts = $local_ts"
        echo "        remote_ts = $VPN_REMOTE_NETS"
        echo "        esp_proposals = $VPN_ESP"
        [ -n "$VPN_ESP_LIFETIME" ] && echo "        rekey_time = ${VPN_ESP_LIFETIME}s"
        echo "        start_action = start"
        echo "        dpd_action = restart"
        echo "        close_action = restart"
        echo "      }"
        echo "    }"
        echo "  }"
        echo "}"
    } > "$VPN_DIR/swanctl.conf"
    umask 077
    {
        echo "secrets {"
        if [ "$VPN_AUTH" = psk ]; then
            echo "  ike-bridge {"; echo "    id = $VPN_LOCAL_ID"; echo "    secret = \"$VPN_PSK\""; echo "  }"
        fi
        if [ -n "$VPN_XAUTH_USER" ]; then
            echo "  xauth-bridge {"; echo "    id = $VPN_XAUTH_USER"; echo "    secret = \"$VPN_XAUTH_PASSWORD\""; echo "  }"
        fi
        echo "}"
    } > "$VPN_DIR/secrets.conf"
    if [ "$VPN_AUTH" = cert ]; then
        mkdir -p "$VPN_DIR/x509" "$VPN_DIR/x509ca" "$VPN_DIR/private"
        if [ ! -r "${VPN_CERT_FILE:-}" ] || [ ! -r "${VPN_KEY_FILE:-}" ] || [ ! -r "${VPN_CA_FILE:-}" ]; then
            die "for cert authentication set VPN_CERT_FILE, VPN_KEY_FILE and VPN_CA_FILE to readable files"
        fi
        cp "$VPN_CERT_FILE" "$VPN_DIR/x509/bridge.pem"; cp "$VPN_CA_FILE" "$VPN_DIR/x509ca/ca.pem"; cp "$VPN_KEY_FILE" "$VPN_DIR/private/bridge.key"
    fi
    {
        echo "VPN_REMOTE_NETS=$VPN_REMOTE_NETS"
        echo "VPN_SNAT=${VPN_SNAT:-1}"
        echo "VPN_CONTAINER_IP=$CONTAINER_IP"
        echo "VPN_BRIDGE_IF=$BRIDGE"
        echo "VPN_PUBLISH=$VPN_PUBLISH"
        echo "VPN_NETBIRD_IF=$VPN_NETBIRD_IF"
        echo "VPN_SUBNET=$SUBNET"
        echo "VPN_WAN_IF=$WAN_IF"
    } > "$VPN_DIR/bridge.env"
    chmod 600 "$VPN_DIR/secrets.conf" "$VPN_DIR/bridge.env"
fi

# ---- 3. the image ------------------------------------------------------------------------------------------------------------------
ctx="$(mktemp -d)"
trap 'rm -r "$ctx"' EXIT
fetch() {
    if [ -n "$REPO" ] && [ -f "$REPO/$1" ]; then cp "$REPO/$1" "$2"
    else download "$RAW_URL/$1" "$2"; fi
}
if [ "$DRY" = 1 ]; then
    say "[dry run] fetch docker/vpn-bridge/Dockerfile and entrypoint.sh; docker build --network host -t $IMAGE"
else
    fetch docker/vpn-bridge/Dockerfile "$ctx/Dockerfile"
    fetch docker/vpn-bridge/entrypoint.sh "$ctx/entrypoint.sh"
    say "Building $IMAGE (a few minutes the first time, quick when nothing changed; --network host because the default Docker network cannot resolve names on routers)"
    docker build --network host -t "$IMAGE" "$ctx"
fi

# ---- 4. the router's firewall (RutOS) ----------------------------------------------------------------------------------------------
if is_rutos; then
    say "RutOS firewall: bind the docker zone to the bridges, let containers out to $WAN_IF, let replies back in."
    if [ "$DRY" = 1 ]; then say "[dry run] uci: firewall.docker.device += docker0 $BRIDGE; forwarding docker -> $WAN_IF; DOCKER-USER ESTABLISHED accept"; else
        cp /etc/config/firewall "$VPN_DIR/firewall.bak-$(date +%Y%m%d%H%M%S)"
        # The zone is created bound to a network named "docker" that does not exist, so nothing from docker0 is matched.
        uci -q delete firewall.docker.network || true
        for dev in docker0 "$BRIDGE"; do
            uci -q get firewall.docker.device 2>/dev/null | grep -qw "$dev" || uci add_list firewall.docker.device="$dev"
        done
        if ! uci show firewall 2>/dev/null | grep -q "src='docker'"; then
            uci add firewall forwarding >/dev/null
            uci set firewall.@forwarding[-1].src=docker
            uci set firewall.@forwarding[-1].dest="$WAN_IF"
        fi
        uci commit firewall
        /etc/init.d/firewall reload >/dev/null 2>&1 || true
    fi
fi

# ---- 5. the network and the container ----------------------------------------------------------------------------------------------
docker network inspect "$NET" >/dev/null 2>&1 || run docker network create --subnet "$SUBNET" --gateway "$HOST_IP" -o "com.docker.network.bridge.name=$BRIDGE" "$NET" >/dev/null
run docker rm -f "$NAME" >/dev/null 2>&1 || true
run docker run -d --name "$NAME" --network "$NET" --ip "$CONTAINER_IP" --cap-add NET_ADMIN --cap-add NET_RAW \
    --sysctl net.ipv4.ip_forward=1 --restart unless-stopped \
    -e "VPN_REMOTE_NETS=$VPN_REMOTE_NETS" -e "VPN_SNAT=${VPN_SNAT:-1}" -e "VPN_PUBLISH=$VPN_PUBLISH" \
    -v "$VPN_DIR:/etc/vpn-bridge:ro" "$IMAGE" >/dev/null
say "Container $NAME started at $CONTAINER_IP on $BRIDGE."

# ---- 6. the routes: a small service keeps them (and the firewall rule) in place across restarts of Docker and the router -----------
if [ "$DRY" = 1 ]; then say "[dry run] write $ROUTES_SCRIPT and $INIT_SCRIPT, enable and start it"; else
    cat > "$ROUTES_SCRIPT" <<'E'
#!/bin/sh
# keeps the routes to the networks behind the IPsec tunnel pointing at the bridge container, and the firewall rule for its replies
. "$(dirname "$0")/bridge.env"
while true; do
    for n in $(echo "$VPN_REMOTE_NETS" | tr ',' ' '); do
        ip route replace "$n" via "$VPN_CONTAINER_IP" dev "$VPN_BRIDGE_IF" 2>/dev/null || true
    done
    if [ -n "$VPN_PUBLISH" ] && command -v iptables >/dev/null 2>&1; then
        # published services: what the container forwards to NetBird leaves the router with the router's own mesh address
        iptables -t nat -C POSTROUTING -s "$VPN_SUBNET" -o "$VPN_NETBIRD_IF" -j MASQUERADE 2>/dev/null \
            || iptables -t nat -A POSTROUTING -s "$VPN_SUBNET" -o "$VPN_NETBIRD_IF" -j MASQUERADE
    fi
    if command -v iptables >/dev/null 2>&1 && iptables -S DOCKER-USER >/dev/null 2>&1; then
        iptables -C DOCKER-USER -i "$VPN_WAN_IF" -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT 2>/dev/null \
            || iptables -I DOCKER-USER 1 -i "$VPN_WAN_IF" -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
    fi
    sleep 20
done
E
    chmod 755 "$ROUTES_SCRIPT"
    if [ -d /etc/init.d ] && [ -f /etc/rc.common ]; then
        cat > "$INIT_SCRIPT" <<E
#!/bin/sh /etc/rc.common
START=99
USE_PROCD=1
start_service() {
    procd_open_instance
    procd_set_param command /bin/sh "$ROUTES_SCRIPT"
    procd_set_param respawn
    procd_close_instance
}
E
        chmod 755 "$INIT_SCRIPT"
        "$INIT_SCRIPT" enable
        "$INIT_SCRIPT" restart 2>/dev/null || "$INIT_SCRIPT" start
        say "Route keeper installed: $INIT_SCRIPT"
    else
        say "No init system I know here: run 'sh $ROUTES_SCRIPT &' at boot (a systemd unit or rc.local), it only needs to stay running."
        nohup sh "$ROUTES_SCRIPT" >/dev/null 2>&1 &
    fi
fi

say ""
say "Done. Check the tunnel in a minute: sh vpn-bridge-private.sh status"
say "Last step, in the NetBird dashboard (this is the part the router cannot do): Network Routing -> Networks -> add a network with the"
say "resource(s) $VPN_REMOTE_NETS, add THIS router's NetBird peer as its routing peer (masquerade on), and an access control policy from the"
say "groups that should reach it. Test from another NetBird peer: curl or ping an address inside $VPN_REMOTE_NETS."
if [ "$VPN_MODE" = routed ]; then
    say "Routed mode: the other site must route $VPN_LOCAL_NETS back through the tunnel and allow it in its firewall policy. Check on a server there"
    say "which source address arrives: it should be the NetBird peer's own address."
fi
