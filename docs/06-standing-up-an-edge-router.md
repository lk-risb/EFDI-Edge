# 06 — Set up and manage an edge router

Commands marked *router* run on the router OS, *pod* inside `docker exec -it efdi-edge bash`, *gateway* on the gateway.

## `edge-setup.sh`

`sh scripts/edge-setup.sh` (plain `sh`) asks for the CPU, where it runs, the package manager and the role (`zenoh` or `vpn`, see [07](07-vpn-to-vpn-bridge.md)).

| Where | What it does |
|---|---|
| `hardware` | Linux machine or VM: runs `install.sh` |
| `container` | Debian or Ubuntu container: checks `/home/efdi` volume and host network, then `install.sh` |
| `router` | Router OS with `opkg` or `apk`: installs Docker if missing, offers a larger disk, builds and starts the pod |

Unattended: `EFDI_SETUP_ARCH`, `EFDI_SETUP_ENV`, `EFDI_SETUP_PM`, `EFDI_SETUP_ROLE`, `EFDI_SETUP_YES=1`. `EFDI_SETUP_DRY_RUN=1` changes nothing.

## Checklist

1. *router*: correct clock (`date -u`), NetBird connected. A router OS also needs the pod ([05](05-edge-hardware.md)).
2. Optional LAN for sensors: for example `10.0.0.1/29`, DHCP start 2, limit 5. Change it while connected over NetBird. On RutOS, add no port forward and do not use "Open ports on router" for the sensor ports.
3. *gateway*: add the router's namespace (`xx/org/site-a-edge`) under **Config → Edge routers** and apply.
4. *gateway*: to decode this router's ASTERIX, set these (WebUI, Sensors and data sources) and restart `asterix-bridge`:
   ```
   ASTERIX_ZENOH_UPSTREAM_ENDPOINT=tcp/127.0.0.1:7448
   ASTERIX_ZENOH_UPSTREAM_ROOT=xx/org/site-a-edge
   ```
5. Install ([03](03-bootstrap-and-install.md)).
6. `scripts/start.sh`, Enter, then `scripts/health.sh`.
7. Check: the router shows on the gateway's topology page. Send a test datagram from the sensor LAN; it appears on `<root>/raw/udp/ingress`. Until the gateway approves the router, data is dropped.

## What the gateway lets an edge do

The gateway's Zenoh ACL, set on its Config page, enforces this:

- The router publishes and answers only under its own namespace.
- It receives only `<namespace>/ctl/cmd` (signed commands).
- It receives no other data from the gateway.
- With **Trusted peers** filled in on the gateway, an unlisted certificate gets nothing.

## NetBird policy

| Rule | Value |
|---|---|
| Edge to gateway | groups `EDGE` → `GATEWAY`, TCP 7447, one-way (UDP 7449 only for QUIC) |
| Edge to gateway console | `EDGE` → `GATEWAY`, TCP 443 (intent, enrollment, deploy credential) |
| Certificate renewal | with `EFDI_RENEW_URLS`: `EDGE` → efdi-join hosts, TCP 8000. Without it: `EDGE` → CA host, TCP 9000; whoever gets there can take the CA's encrypted keys |
| Private git remote | `EDGE` → git host, TCP 443 |
| Administration | admin group → `EDGE`, TCP 22 and 443 |
| Edge to edge (mesh only) | `EDGE` ↔ `EDGE`, TCP 7447 |
| Never | `All` as source or destination; `GATEWAY` → `EDGE` on all ports |

Put each router only in `EDGE`. Delete the default "All to All" policy, but keep your own SSH path. Check: `nc -zv gateway.example.org 7447` from the router. `ping` needs an ICMP rule.

## Signed commands (`edge-control`)

The router obeys a command on `<root>/ctl/cmd` only if:

- it is signed by a certificate that chains to `efdi-ca-root.pem`;
- the signer is in `EDGE_CONTROL_SIGNERS` (default `EFDI_PARENT_NAMESPACE`, else `gateway1`), on the gateway list, or named `gateway<N>`;
- it is addressed to this router, less than 5 minutes old, with a higher counter than the last one.

Answers go to `<root>/ctl/status`. The gateway sends with `POST /api/edge-control/send` or from its Fleet page.

| Action | Does |
|---|---|
| `status` | services, version, clock, certificate end, disk, settings, update results, deploy history |
| `restart` | restart one service |
| `restart_pod` | restart the container |
| `reboot` | reboot the device (in a container needs `EFDI_HOST_REBOOT_CMD`) |
| `config` | set `.env` keys (`args.set`) |
| `logs` | last lines of a service log (at most 500) |
| `exec` | run `argv` or `shell`, 1 to 900 s, output cut at 16 kB |
| `update` | `{"to": tag}` or `{"rollback": true}` through `update.sh`; answers `started`, result is in `status` |
| `os_update` | `update.sh --os-only`; result is in `status` |
| `self_destruct` | wipe, see below |

`config` writes a `.bak-edge-control` copy. `EDGE_CONTROL_ROOT` and `EDGE_CONTROL_SIGNERS` are always refused. `EDGE_TRANSLATE`, `EDGE_TRANSLATE_CATEGORIES` and `EDGE_BUFFER_SAMPLES` have range checks. One bad value refuses the whole command. Restart the affected service afterwards.

Anyone who controls a `gateway<N>` certificate from your CA can command every router. Protect the provisioner password. When a gateway gets a new CA or name, update the routers before the gateway.

### Settings and releases pulled from the gateway

About every 5 minutes `edge-control` asks `$GATEWAY_WEBUI_URL/api/intent/fetch` for a signed document: settings, release, rollback, gateway list, mesh and release signers. It applies only a valid, newer one. `EDGE_INTENT_PULL=0` turns it off. State: `<POD_STATE_DIR>/intent-applied.json`; history: `deploy-history.jsonl`.

A private git remote gets its read credential from the gateway, only while the router is on the gateway's list. Nothing is stored on the router.

## Edge mesh

Edge routers can carry each other's data when one has lost its gateway link. List two or more routers under Edge routers on the gateway; the mesh turns on and each router configures itself (backup `.bak-mesh-<time>`, restored if the router does not start). State: `<POD_STATE_DIR>/mesh.json`.

Without a gateway, set these in `compose/.env` and run `install.sh` or `update.sh`:

```
EDGE_MESH_PEERS=north-edge=tls/north-edge.example.org:7447,south-edge
EDGE_MESH_KEYS=xx/org/north-edge/**,xx/org/south-edge/**
EDGE_MESH_UPSTREAM=gateway1
```

`name=endpoint` means this router dials; a bare name means the peer dials. `EDGE_MESH_UPSTREAM` also carries the mesh keys up to the gateway. `**` alone and `@` keys are refused.

WARNING: a mesh member can publish under another member's name. List only routers you trust equally, and remove a lost one.

## Service isolation

The service user is in the `docker` group, which equals root. Therefore `scripts/confine.sh` starts `edge-udp-ingress`, `edge-translate`
and `presence` without Docker, `sudo` or keys, and with a read-only disk. `edge-control`, `supervisor`, `router-watchdog` and `cert-renewer`
are not confined. `scripts/health.sh` fails when a service is not cut off. In the pod container there is no Docker to reach, so this check is skipped.

A service that writes a new state file must be listed in `scripts/confine.sh`.

## Backup

```bash
scripts/backup.sh                    # make
scripts/backup.sh list
scripts/backup.sh restore <archive>
```

- Contents: `compose/.env`, certificates and trust files, Zenoh config and TLS. Not logs, caches, storage or radar positions.
- AES-256 with a passphrase from a hidden prompt or `BACKUP_PASSPHRASE_FILE`. Without it the archive is useless.
- `BACKUP_DIR` (default `<POD_STATE_DIR>/backups/app`), `BACKUP_KEEP` (14). `BACKUP_SCP=user@host:/path/` copies off the router (known host key; `BACKUP_SCP_KEY`).
- Restore shows the archive, asks you to type `restore` (`BACKUP_YES=1` skips), saves what it overwrites, and needs `scripts/start.sh` afterwards.

Back up before a certificate change or an update that changes the config.

## Wipe

WARNING: these commands cannot be undone. Flash keeps old blocks, so this reduces damage only. Run the dry run first.

| Where | Command |
|---|---|
| Linux host or pod | `sudo scripts/self-destruct.sh` (dry run), `--execute`. Without `sudo` the service files in `/etc/systemd/system` stay |
| RutOS host | `sh scripts/router/self-destruct-host.sh`, then `--execute` |

`--execute` asks you to type `WIPE <hostname>`, or takes `--confirm "WIPE <hostname>"`. The host script also has `--discard <device>` (`blkdiscard` of a partition that holds only EFDI).

From the gateway, `self_destruct` needs `WIPE <router hostname>`. In a pod, set `EFDI_HOST_WIPE_CMD` (an ssh command to the host script); without it only the pod is wiped.

After any wipe or loss: remove the NetBird peer, remove the router from the gateway's Config page and revoke its certificate.
