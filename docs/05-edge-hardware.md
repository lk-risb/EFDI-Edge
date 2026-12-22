# 05 — Hardware, pod, UDP port and buffering

The edge needs a 64-bit CPU (x86_64 or arm64), Linux or a router OS with Docker, and a network path to the gateway.

| Device | Path |
|---|---|
| Linux with `apt` or `dnf` (mini PC, single-board computer, VM) | `scripts/install.sh` directly ([03](03-bootstrap-and-install.md)) |
| Router OS without `bash`, `apt`, `systemd` (Teltonika RutOS) | one Debian 13 container, the pod, below |

## The pod (example: Teltonika RUTC50)

```
router (RutOS): NetBird (wt0)
└── Docker: container efdi-edge (--network host, volume efdi-edge-home -> /home/efdi)
    ├── zenohd 1.9.0 (native), Python services
    └── repository, certificates, state
```

Without a `docker` command in the pod, the scripts run Zenoh natively. `EFDI_ZENOH_MODE=docker|native` overrides this.

### Requirements

- Docker package installed and NetBird connected: `ip -4 addr show wt0` shows the mesh address. Another interface name: `EFDI_NETBIRD_IFACE`.
- `uname -m` prints `aarch64` or `x86_64`.
- SSH as `root`.

### 1. Move Docker data to the eMMC

The internal flash (about 440 MB) is too small. On the router:

```sh
df -h
mkdir -p /usr/local/mnt/mmcblk0p3/docker
uci set dockerd.globals.data_root='/usr/local/mnt/mmcblk0p3/docker/'
uci commit dockerd
/etc/init.d/dockerd restart
docker info | grep -i 'root dir'        # must show the eMMC path
```

Check the path again after a reboot.

WARNING: restoring a RutOS configuration backup reinstalls Docker and resets the data directory. The pod and its volume are lost. A backup also copies the NetBird key, passwords, LAN address and host name. Never restore one router's backup on another.

### 2. Build the image

From a clone on your computer:

```sh
tar -C docker/pod -c . | ssh root@<router> 'docker build --network host -t efdi-edge-pod:1.9.0 -'
```

`--network host` is necessary; the default Docker network cannot resolve names on RutOS. The image checks `zenohd`, `step` and `gitleaks` against pinned SHA-256 values. An image built elsewhere must be `linux/arm64` for this router: `docker save ... | gzip | ssh root@<router> 'gunzip | docker load'`.

### 3. Start the pod

```sh
scp scripts/router/pod-run.sh root@<router>:/tmp/
ssh root@<router> 'sh /tmp/pod-run.sh'
```

It needs 1 GiB free (`EFDI_POD_MIN_FREE_MB`). Running it again replaces the container and keeps the volume.

### 4. Install inside the pod

```sh
docker exec -it efdi-edge bash
git clone --recurse-submodules https://github.com/lk-risb/EFDI-Edge.git
cd EFDI-Edge && scripts/install.sh
```

The pod uses the router's DNS, which does not know NetBird names. Give the endpoint as an IP (`tls/192.0.2.10:7447`), or add a DNS entry on the router:

```sh
uci add dhcp domain
uci set dhcp.@domain[-1].name='ca.example.org'
uci set dhcp.@domain[-1].ip='192.0.2.20'
uci commit dhcp
/etc/init.d/dnsmasq restart
```

The container restarts with the router, and its entrypoint runs `start.sh --restore`.

### Rebuild the image

Copy `pod-run.sh` and `pod-rebuild.sh` to the router, then run `sh pod-rebuild.sh`. It builds first, then replaces the pod on the same volume. It starts the old image again if the new pod fails.

### Isolated pod network (optional)

By default the pod shares the router's network. To limit it:

```sh
EFDI_POD_ISOLATED=1 EFDI_POD_UDP_BIND=<LAN address> sh pod-run.sh
sh isolate-pod.sh --gateway-ip <gateway IP> [--quic] [--webui-port N] [--ca <ip>] [--forgejo <ip>] [--dns <ip>]
```

The second command prints firewall rules; add `--execute` to apply them, `--remove --execute` to remove them. All outgoing traffic of the pod is dropped except those destinations. The rules do not survive a firewall restart, so apply them again at boot.

## UDP dump port

`edge-udp-ingress` publishes every datagram unchanged, in a RawEnvelope (bytes, sender, time, sequence), on `<prefix>/<name>/raw/udp/ingress`. The gateway decodes.

| Setting in `compose/.env` | Default | Meaning |
|---|---|---|
| `UDP_INGRESS_PORT` | 50000 | port |
| `UDP_INGRESS_BIND` | the LAN address (asked by installer) | listen address; keeps the port off WAN and mesh |
| `UDP_INGRESS_ALLOW_SOURCE` | the LAN network (asked) | allowed senders, comma-separated. Empty: the service does not start, unless `UDP_INGRESS_ALLOW_ANY=1` |
| `UDP_INGRESS_DISPATCH` | installer writes `asterix,cot,nvg` | protocols also published on their own topic |
| `ASTERIX_CATEGORIES` | all | categories for `raw/asterix/cat<N>` |
| `UDP_INGRESS_MULTICAST_GROUP`, `UDP_INGRESS_MULTICAST_INTERFACE` | off | multicast |

Plain UDP has no password, so the network is the protection. Use a small sensor LAN (for example a `/29`) and add no port forward. Test from that LAN:

```sh
echo hello | nc -u -w1 <router LAN address> 50000
```

`<root>/_meta/streams` carries counters per type and sender.

## Buffering a cut link

Two layers, both for data the gateway missed.

| Setting | Default | Meaning |
|---|---|---|
| `EDGE_BUFFER_SAMPLES` | 5000 (0 = off) | last N samples per topic in RAM. Covers N divided by datagrams per second. Lost at restart |
| `EDGE_BUFFER_MAX_DATAGRAM` | 4096 | larger samples are sent, not kept |
| `EDGE_SPOOL_MB` | 256 (0 = off) | disk spool size |
| `EDGE_SPOOL_HOURS` | 72 | disk spool age |
| `EDGE_SPOOL_DIR` | `<POD_STATE_DIR>/spool` | disk spool place |

The gateway recovers the RAM buffer unless its `EFDI_RECOVER_RAW=0`.

The disk spool is written only while the gateway link is down. Oldest data is dropped first. The gateway pulls it after the link returns and acknowledges after it stored it. It goes to the gateway's history only, never to TAK or SitaWare.

The spool never keeps a radar position:

- Translated track views (`.../tracks/v1`) are kept; polar and site fields are refused.
- Raw ASTERIX is kept only for categories 21, 48, 62 and 129. It is not kept while the router spools translated tracks.
- CoT, NVG and JSON are kept only without site or polar words.
- Everything else is counted as `withheld`.

About 1.3 GB holds 72 h at 50 datagrams per second of 100 bytes. Flash wears with writes; set the size accordingly.
