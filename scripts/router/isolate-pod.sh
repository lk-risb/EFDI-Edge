#!/bin/sh
# Egress allowlist for an isolated EFDI-Edge pod (pod-run.sh with EFDI_POD_ISOLATED=1). Plain sh, run as root on the device that hosts the pod.
#   sh isolate-pod.sh --gateway-ip IP [options]            print the rules (dry run, the default)
#   sh isolate-pod.sh --gateway-ip IP [options] --execute  apply them (idempotent: the chain is flushed and refilled)
#   sh isolate-pod.sh --remove --execute                   take the chain out again
# The pod sits on its own bridge (EFDI_POD_NET, default efdi-pod-net, subnet 172.31.77.0/24). Everything it starts toward the outside
# is dropped except the list below; replies to connections it opened are allowed. Nothing can open a connection INTO the pod except the
# published sensor UDP port (that is a docker -p rule, not this script).
#   --gateway-ip IP       the gateway's NetBird address (required)       --gateway-port N   Zenoh mTLS port (default 7447)
#   --quic                also allow UDP 7449 to the gateway             --webui-port N     gateway console port for intent / enrolment (default 443)
#   --ca IP[:PORT]        step-ca for certificate renewal (default port 9000)
#   --forgejo IP[:PORT]   git remote for update.sh (default port 443)    --dns IP           resolver the pod uses (repeat for more)
#   --subnet CIDR         pod subnet (default 172.31.77.0/24)
set -eu
SUBNET="172.31.77.0/24"; GW_IP=""; GW_PORT=7447; QUIC=0; WEBUI=443; CA=""; FORGEJO=""; DNS=""; EXECUTE=0; REMOVE=0
CHAIN="EFDI-POD-EGRESS"
die() { echo "isolate-pod: $*" >&2; exit 1; }
ipv4() { echo "$1" | grep -Eq '^[0-9]{1,3}(\.[0-9]{1,3}){3}$' || die "not an IPv4 address: $1"; }
port() { case "$1" in ''|*[!0-9]*) die "not a port: $1" ;; esac; if [ "$1" -lt 1 ] || [ "$1" -gt 65535 ]; then die "port out of range: $1"; fi; }
while [ $# -gt 0 ]; do
    case "$1" in
        --gateway-ip) GW_IP="${2:?}"; shift 2 ;;
        --gateway-port) GW_PORT="${2:?}"; shift 2 ;;
        --quic) QUIC=1; shift ;;
        --webui-port) WEBUI="${2:?}"; shift 2 ;;
        --ca) CA="${2:?}"; shift 2 ;;
        --forgejo) FORGEJO="${2:?}"; shift 2 ;;
        --dns) DNS="$DNS ${2:?}"; shift 2 ;;
        --subnet) SUBNET="${2:?}"; shift 2 ;;
        --execute) EXECUTE=1; shift ;;
        --remove) REMOVE=1; shift ;;
        *) die "unknown option $1" ;;
    esac
done
echo "$SUBNET" | grep -Eq '^[0-9]{1,3}(\.[0-9]{1,3}){3}/[0-9]{1,2}$' || die "bad --subnet"

rules=""
add() { rules="$rules
$*"; }
if [ "$REMOVE" = 1 ]; then
    add "iptables -D DOCKER-USER -s $SUBNET -j $CHAIN 2>/dev/null || true"
    add "iptables -F $CHAIN 2>/dev/null || true"
    add "iptables -X $CHAIN 2>/dev/null || true"
else
    [ -n "$GW_IP" ] || die "--gateway-ip is required"
    ipv4 "$GW_IP"; port "$GW_PORT"; port "$WEBUI"
    add "iptables -N $CHAIN 2>/dev/null || true"
    add "iptables -F $CHAIN"
    add "iptables -A $CHAIN -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT"
    add "iptables -A $CHAIN -d $GW_IP -p tcp --dport $GW_PORT -j ACCEPT"
    [ "$QUIC" = 1 ] && add "iptables -A $CHAIN -d $GW_IP -p udp --dport 7449 -j ACCEPT"
    add "iptables -A $CHAIN -d $GW_IP -p tcp --dport $WEBUI -j ACCEPT"
    if [ -n "$CA" ]; then
        ca_ip="${CA%%:*}"; ca_port="9000"; case "$CA" in *:*) ca_port="${CA#*:}" ;; esac
        ipv4 "$ca_ip"; port "$ca_port"; add "iptables -A $CHAIN -d $ca_ip -p tcp --dport $ca_port -j ACCEPT"
    fi
    if [ -n "$FORGEJO" ]; then
        fj_ip="${FORGEJO%%:*}"; fj_port="443"; case "$FORGEJO" in *:*) fj_port="${FORGEJO#*:}" ;; esac
        ipv4 "$fj_ip"; port "$fj_port"; add "iptables -A $CHAIN -d $fj_ip -p tcp --dport $fj_port -j ACCEPT"
    fi
    for d in $DNS; do ipv4 "$d"; add "iptables -A $CHAIN -d $d -p udp --dport 53 -j ACCEPT"; add "iptables -A $CHAIN -d $d -p tcp --dport 53 -j ACCEPT"; done
    add "iptables -A $CHAIN -j DROP"
    add "iptables -D DOCKER-USER -s $SUBNET -j $CHAIN 2>/dev/null || true"
    add "iptables -I DOCKER-USER 1 -s $SUBNET -j $CHAIN"
fi

if [ "$EXECUTE" = 1 ]; then
    [ "$(id -u)" = 0 ] || die "--execute needs root"
    iptables -L DOCKER-USER -n >/dev/null 2>&1 || die "no DOCKER-USER chain: is Docker running?"
    echo "$rules" | while IFS= read -r line; do [ -n "$line" ] && sh -c "$line"; done
    echo "applied. Rules are not persistent across a reboot of the host firewall: re-run after boot (or from the pod's start hook)."
else
    echo "# dry run (add --execute to apply)"; echo "$rules" | sed '1d'
fi
