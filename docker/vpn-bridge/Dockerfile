# The VPN-to-VPN bridge: strongSwan (IPsec client) in its own network namespace. On a Teltonika RutOS router the same strongSwan in the
# host's namespace did not carry traffic (the handshake worked, the data path did not), while in a container's own namespace it does.
FROM debian:13
RUN apt-get update \
 && apt-get install -y --no-install-recommends strongswan-swanctl strongswan-charon libcharon-extra-plugins \
        libstrongswan-standard-plugins libstrongswan-extra-plugins iptables iproute2 procps iputils-ping curl ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && update-alternatives --set iptables /usr/sbin/iptables-legacy \
 && update-alternatives --set ip6tables /usr/sbin/ip6tables-legacy
COPY entrypoint.sh /usr/local/bin/vpn-bridge-entrypoint
RUN chmod 755 /usr/local/bin/vpn-bridge-entrypoint
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 CMD swanctl --list-sas 2>/dev/null | grep -q ESTABLISHED
ENTRYPOINT ["/usr/local/bin/vpn-bridge-entrypoint"]
