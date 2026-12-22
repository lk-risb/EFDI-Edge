<div align="center">

# EFDI-Edge

**A small Zenoh router for a box connected to sensors, controlled from a gateway.**

[![License](https://img.shields.io/badge/License-Apache--2.0-blue)](LICENSE)

</div>

The router takes sensor data from the LAN and sends it to a [gateway](https://github.com/lk-risb/EFDI-Gateway) over mTLS. It has no web console. The gateway controls it with signed commands.

```
sensors --UDP--> [ edge router: zenohd + services ] --mTLS 7447--> gateway
                                                  <--signed commands--
```

## Services

| Service | Does |
|---|---|
| `zenoh` | Zenoh router. mTLS to the gateway, plain TCP on loopback (7448) for local services |
| `edge-udp-ingress` | Publishes every datagram from the UDP dump port (default 50000) |
| `edge-control` | Runs signed gateway commands and pulls the gateway's settings and releases |
| `edge-translate` | Optional ASTERIX translation on the router ([08](docs/08-translation-and-router-features.md)) |
| `admin-control` | Local HTTP control agent, bound to loopback |
| `presence` | Declares liveliness tokens for the running services |
| `supervisor` | Restarts a crashed service |
| `router-watchdog` | Restarts a router that stops accepting sessions |
| `cert-renewer` | Renews the certificate from the step-ca |

The router is a Docker container, or a native `zenohd` inside the pod container on a router OS. The other services are Python or shell processes with PID files.

## Install

On Debian 13 (x86_64 or arm64):

```bash
curl -fsSL https://raw.githubusercontent.com/lk-risb/EFDI-Edge/main/scripts/install.sh | bash
```

On a machine where you do not know the path, run `sh scripts/edge-setup.sh` from a clone. It asks for the CPU, the environment and the role.

## Operate

```bash
scripts/start.sh              # menu: choose services
scripts/start.sh --restore    # start the last selection
scripts/stop.sh               # stop everything
scripts/stop.sh zenoh         # stop only the router
scripts/health.sh             # check the router
scripts/update.sh             # update
tail -f <POD_STATE_DIR>/logs/<service>.log
```

## Documentation

- Install: [English](docs/03-bootstrap-and-install.md), [lietuviškai](docs/03-diegimas-ir-paruosimas.md)
- Problems, update: [English](docs/04-troubleshooting.md), [lietuviškai](docs/04-dazniausios-problemos.md)
- Pod, UDP, buffers: [English](docs/05-edge-hardware.md), [lietuviškai](docs/05-edge-iranga.md)
- Manage a router: [English](docs/06-standing-up-an-edge-router.md), [lietuviškai](docs/06-edge-router-paruosimas.md)
- VPN bridge: [English](docs/07-vpn-to-vpn-bridge.md), [lietuviškai](docs/07-vpn-su-vpn-jungtis.md)
- Translation: [English](docs/08-translation-and-router-features.md), [lietuviškai](docs/08-vertimas-edge-ir-router-galimybes.md)
- Many routers: [Ansible](ansible/README.md)

## License

Apache-2.0. See [`LICENSE`](LICENSE).
