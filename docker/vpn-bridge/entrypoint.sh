#!/bin/sh
# VPN-to-VPN bridge container: runs the strongSwan IKE daemon, loads /etc/vpn-bridge/swanctl.conf (and the secrets file next to it),
# and keeps source NAT in place so traffic forwarded from the router's other VPN (NetBird) leaves through the tunnel with the
# tunnel's virtual IP as its source, which is the only source address the remote end accepted in the tunnel.
#
# Environment:  VPN_REMOTE_NETS  comma-separated networks behind the tunnel that get source NAT (default: none)
#               VPN_SNAT=0       do not source-NAT (the remote side has return routes to the networks in local_ts)
#               VPN_PUBLISH      services on the NetBird side the remote end may start connections to, comma-separated
#                                [tcp:|udp:]<port on the tunnel address>=<NetBird address>:<port>  (default protocol tcp), e.g. 8443=100.64.10.6:443
#                                The tunnel address is the virtual IP; replies are masqueraded so the peer sees this router's own address.
set -eu
CONF_DIR=/etc/vpn-bridge
[ -f "$CONF_DIR/swanctl.conf" ] || { echo "vpn-bridge: $CONF_DIR/swanctl.conf is missing"; exit 1; }
mkdir -p /etc/swanctl
cp "$CONF_DIR/swanctl.conf" /etc/swanctl/swanctl.conf
[ -f "$CONF_DIR/secrets.conf" ] && cat "$CONF_DIR/secrets.conf" >> /etc/swanctl/swanctl.conf
[ -d "$CONF_DIR/x509" ] && { mkdir -p /etc/swanctl/x509; cp "$CONF_DIR"/x509/* /etc/swanctl/x509/ 2>/dev/null || true; }
[ -d "$CONF_DIR/x509ca" ] && { mkdir -p /etc/swanctl/x509ca; cp "$CONF_DIR"/x509ca/* /etc/swanctl/x509ca/ 2>/dev/null || true; }
[ -d "$CONF_DIR/private" ] && { mkdir -p /etc/swanctl/private; cp "$CONF_DIR"/private/* /etc/swanctl/private/ 2>/dev/null || true; chmod 600 /etc/swanctl/private/* 2>/dev/null || true; }
sysctl -w net.ipv4.ip_forward=1 >/dev/null 2>&1 || true

/usr/lib/ipsec/charon &
CHARON=$!
i=0
while [ ! -S /var/run/charon.vici ] && [ "$i" -lt 30 ]; do sleep 1; i=$((i + 1)); done
swanctl --load-all

current_vip=""
while kill -0 "$CHARON" 2>/dev/null; do
    # the virtual IP the remote end gave us: the child SA's "local x.x.x.x/32" line
    vip="$(swanctl --list-sas 2>/dev/null | awk '/^ +local +[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+\/32/ {sub(/\/32.*/, "", $2); print $2; exit}')"
    if [ -n "$vip" ] && [ "$vip" != "$current_vip" ]; then
        if [ "${VPN_SNAT:-1}" = 1 ] && [ -n "${VPN_REMOTE_NETS:-}" ]; then
            for net in $(echo "$VPN_REMOTE_NETS" | tr ',' ' '); do
                if [ -n "$current_vip" ]; then iptables -t nat -D POSTROUTING -d "$net" -j SNAT --to-source "$current_vip" 2>/dev/null || true; fi
                iptables -t nat -C POSTROUTING -d "$net" -j SNAT --to-source "$vip" 2>/dev/null \
                    || iptables -t nat -A POSTROUTING -d "$net" -j SNAT --to-source "$vip"
            done
            echo "vpn-bridge: tunnel up, virtual IP $vip, source NAT for ${VPN_REMOTE_NETS}"
        fi
        for entry in $(echo "${VPN_PUBLISH:-}" | tr ',' ' '); do
            proto=tcp; spec="$entry"
            case "$entry" in tcp:*|udp:*) proto="${entry%%:*}"; spec="${entry#*:}" ;; esac
            tunport="${spec%%=*}"; target="${spec#*=}"; thost="${target%:*}"; tport="${target##*:}"
            if [ -n "$current_vip" ]; then
                iptables -t nat -D PREROUTING -d "$current_vip" -p "$proto" --dport "$tunport" -j DNAT --to-destination "$target" 2>/dev/null || true
            fi
            iptables -t nat -C PREROUTING -d "$vip" -p "$proto" --dport "$tunport" -j DNAT --to-destination "$target" 2>/dev/null \
                || iptables -t nat -A PREROUTING -d "$vip" -p "$proto" --dport "$tunport" -j DNAT --to-destination "$target"
            iptables -t nat -C POSTROUTING -d "$thost" -p "$proto" --dport "$tport" -j MASQUERADE 2>/dev/null \
                || iptables -t nat -A POSTROUTING -d "$thost" -p "$proto" --dport "$tport" -j MASQUERADE
            echo "vpn-bridge: published $proto $vip:$tunport -> $target"
        done
        current_vip="$vip"
    fi
    sleep 10
done
echo "vpn-bridge: charon exited"
exit 1
