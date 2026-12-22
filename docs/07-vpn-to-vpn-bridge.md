# 07 — VPN-to-VPN bridge

A router can join its NetBird mesh to an IPsec VPN of another site (for example a FortiGate). This is plain IP routing, not Zenoh. Use one machine for one role: Zenoh router or bridge.

```
NetBird peer -> wt0 -> router host -> br-vpn -> container efdi-vpn-bridge (strongSwan) -> IPsec -> remote gateway
```

- The router's own NetBird is the routing peer. No NetBird runs in Docker.
- strongSwan runs in a container with its own network namespace (`efdi-vpn`, `br-vpn`, `172.30.50.0/29`, container `.2`). In the host namespace of RutOS, the tunnel comes up but carries no packets.
- Traffic from the mesh leaves with the tunnel's virtual IP (source NAT).

## Install

1. Docker with data on the eMMC ([05](05-edge-hardware.md)).
2. Run `sh scripts/edge-setup.sh` and answer `vpn`, or `sh scripts/router/vpn-bridge.sh`. Give the remote gateway, remote networks, IKE version (2, or 1 aggressive) and PSK or certificates.
3. In NetBird: Network Routing, add a network with the remote networks, this router as routing peer (masquerade on), and an access policy.
4. Check: `sh scripts/router/vpn-bridge.sh status`.

`vpn-bridge.sh remove` stops the container and removes the routes; the config stays. The script writes `swanctl.conf` and `secrets.conf` (mode 600) to `VPN_DIR`, fixes the RutOS firewall and installs a service that restores routes after a restart.

Only IKEv2 with a pre-shared key is tested. IKEv1 with XAuth and certificates are untested.

## Settings

| Variable | Meaning |
|---|---|
| `VPN_REMOTE_GW` | remote gateway (required) |
| `VPN_REMOTE_NETS` | networks behind it, CIDR (required) |
| `VPN_MODE` | `nat` (default) or `routed` |
| `VPN_LOCAL_NETS` | local networks in routed mode |
| `VPN_IKE_VERSION` | 2 or 1 |
| `VPN_AUTH` | `psk` or `cert` (`VPN_CERT_FILE`, `VPN_KEY_FILE`) |
| `VPN_PSK_FILE`, `VPN_XAUTH_PASSWORD_FILE` | secrets, in files only |
| `VPN_LOCAL_ID`, `VPN_REMOTE_ID` | IKE identities (`%any` accepts any) |
| `VPN_PROPOSALS`, `VPN_ESP` | phase 1 and 2 proposals; no DH group in ESP means PFS off |
| `VPN_IKE_LIFETIME`, `VPN_ESP_LIFETIME` | seconds |
| `VPN_PUBLISH` | mesh services opened to the remote site |

`EFDI_SETUP_DRY_RUN=1` prints the plan, `EFDI_SETUP_YES=1` confirms. See the script header for all variables.

## Connect to a partner

1. Ask the partner for a separate local ID and key for the router, and for their networks in CIDR. A shared ID makes their gateway drop one client.
2. Make sure you have a second way to reach the router. Back up `/etc/config/firewall`.
3. For a remote router, arm an automatic undo with cron. A background job dies with the SSH session on RutOS.
   ```sh
   cp /etc/config/firewall /root/firewall.bak-vpn; cp /etc/crontabs/root /root/crontab.bak-vpn
   cat > /root/vpn-undo.sh <<EOF
   #!/bin/sh
   [ -f /tmp/vpn-undo-armed ] || exit 0
   [ \$(( \$(date +%s) - \$(cat /tmp/vpn-undo-armed) )) -ge 900 ] || exit 0
   rm -f /tmp/vpn-undo-armed
   sh $PWD/scripts/router/vpn-bridge.sh remove; cp /root/firewall.bak-vpn /etc/config/firewall; /etc/init.d/firewall restart
   EOF
   chmod 700 /root/vpn-undo.sh; date +%s > /tmp/vpn-undo-armed
   echo "* * * * * /root/vpn-undo.sh" >> /etc/crontabs/root
   ```
   Test the undo once before you rely on it. Do not reboot while it is armed: `/tmp` is cleared, which disarms it.
4. Put the key in a file: `umask 077; cat > /root/vpn.psk`, paste, Ctrl-D.
5. Dry run, then install:
   ```sh
   VPN_REMOTE_GW=<address> VPN_REMOTE_NETS=<CIDR> VPN_IKE_VERSION=2 VPN_AUTH=psk VPN_PSK_FILE=/root/vpn.psk \
   VPN_LOCAL_ID=<router ID> VPN_REMOTE_ID=%any VPN_PROPOSALS=aes256-sha256-modp4096 VPN_ESP=aes256-sha256 \
   VPN_IKE_LIFETIME=86400 VPN_ESP_LIFETIME=3600 sh scripts/router/vpn-bridge.sh install
   ```
   The installer refuses a network that the router already reaches, or one wider than /8.
6. Check `status` and ping a partner address from a NetBird peer.
7. When a new SSH session works: `cp /root/crontab.bak-vpn /etc/crontabs/root; rm -f /tmp/vpn-undo-armed; rm /root/vpn.psk`.

Undo: `vpn-bridge.sh remove`, restore the firewall, ask the partner to remove the ID. Keep the partner's settings and key out of this repository.

## By hand

Use the script. To check its result, read `swanctl.conf` in `VPN_DIR` and run `docker exec efdi-vpn-bridge swanctl --list-sas` (the tunnel is `ESTABLISHED`). The same parameters fit the Teltonika IPsec page or FortiClient, but those do not route the mesh.

## Both directions

| Mode | Behaviour | Use when |
|---|---|---|
| `nat` (default) | mesh reaches the remote networks as one address; remote cannot start connections | you do not control the other site |
| `nat` + `VPN_PUBLISH` | chosen mesh services open on the tunnel address: `[tcp:\|udp:]<port>=<NetBird address>:<port>` | the other site needs a few services |
| `routed` | no NAT; every peer visible by its own address | both sides are yours; needs return routes and non-overlapping ranges |

A published service is open to all that reach the tunnel address on that port.

Ask the other site: must they start connections, to which ports, which networks they allow, IKE version and authentication, and whether ranges overlap.

## RutOS problems the script handles

- The `docker` firewall zone is bound to no device, has no forwarding to `wan`, and `DOCKER-USER` rejects replies.
- The container needs legacy `iptables`.
- Images are built with `--network host`.
