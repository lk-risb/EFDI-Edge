#!/usr/bin/env bash
# The router's own LAN, read from its interface, so no site's addresses are written into the scripts. In the Debian pod on a Teltonika the
# pod shares the router's network, so the router's LAN bridge (br-lan; EFDI_LAN_IFACE names another) is visible. On a host without such an
# interface these print nothing, and callers ask the operator instead of guessing.

lan_address() {   # a.b.c.d/nn of the LAN interface, or nothing
    ip -4 -o addr show dev "${EFDI_LAN_IFACE:-br-lan}" 2>/dev/null | awk '{print $4}' | head -1
}

lan_bind() {      # a.b.c.d
    local address
    address="$(lan_address)"
    echo "${address%%/*}"
}

lan_network() {   # a.b.c.0/nn
    local address
    address="$(lan_address)"
    [[ -z "$address" ]] || python3 -c 'import ipaddress, sys; print(ipaddress.ip_interface(sys.argv[1]).network)' "$address" 2>/dev/null
}
