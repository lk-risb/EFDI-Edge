# 03 — Install

This page is for a Linux machine with `apt` or `dnf` and `bash`. For a router OS such as Teltonika RutOS, see [05](05-edge-hardware.md). The full checklist is [06](06-standing-up-an-edge-router.md). For a router without a gateway, and for Windows or macOS, see [09](09-on-its-own.md).

## Before you start

| Need | Notes |
|---|---|
| Debian 13 | RHEL, Rocky and Alma are best effort |
| NetBird setup key and management URL | the installer joins the mesh |
| Gateway WebUI URL | for example `https://gateway.example.org` |
| Zenoh endpoint | for example `tls/gateway1.example.org:7447`. Several with spaces between them: the router sends to all |
| Router name | ends in `-edge`, for example `site-a-edge` |
| Certificate | a one-time step-ca token, an enrollment token, or certificate files |

## Run

```bash
curl -fsSL https://raw.githubusercontent.com/lk-risb/EFDI-Edge/main/scripts/install.sh | bash
```

The first run clones to `/edge` (`INSTALL_DIR` changes it). Run it again after any failure; it keeps earlier answers as defaults.

The installer:

1. Updates the OS, then turns on unattended security upgrades (`EFDI_OS_AUTO_SECURITY=0` skips this). If it asks for a reboot, reboot and run it again.
2. Installs Python 3.10+, OpenSSL, Docker Engine and Compose from Docker's repository. After a new Docker install, log in again and re-run.
3. Asks whether the router is part of the stack or standalone ([09](09-on-its-own.md)). In the stack it goes to the gateway directly or through a T2. Standalone needs no NetBird, gateway URL or certificate.
4. Joins NetBird if needed (`scripts/_netbird.sh`). It asks for the peer name and the setup key, and checks the result. It stops if the machine already has another NetBird identity.
5. Asks for `POD_STATE_DIR` (default `~/efdi-edge-state`).
6. Asks for the gateway URL, router name, endpoint, namespace prefix (default `EFDI`), the data ports ([09](09-on-its-own.md)), UDP listen address and sensor network.
7. Gets the certificate.
8. Writes the router config and `compose/.env`, then starts the services.

The router image is `efdi-zenoh-router:1.10.2-pq-crl-acl-3` (`compose/zenoh-router/`, zenohd 1.10.2 with X25519MLKEM768 and X25519 fallback). It runs as 10001:10001.

On a systemd host the installer enables `efdi-edge.service`, which runs `start.sh --restore` at boot.

## Certificates

| Way | How |
|---|---|
| step-ca (default) | Answer `1`. Give the CA URL, root fingerprint and token. `cert-renewer` renews it |
| Gateway enrollment | Answer `2`. Give the enrollment token. Keys are made on the router; only CSRs leave it |
| Files | Put `<name>-cert.pem`, `<name>-key.pem`, `efdi-ca-root.pem` in `<POD_STATE_DIR>/certs/efdi/` before you install. Not renewed without a step-ca URL |

The holder of the CA provisioner password makes a token with the `step` CLI:

```bash
scripts/pki/new-token.sh https://ca.example.org:9000 <root-fingerprint> site-a-edge
```

The token works once, for a few minutes, for that name. `EFDI_STEP_EXTRA_SANS=192.0.2.5,router.example.org` adds names. To request the certificate without the installer:

```bash
EFDI_STEP_TOKEN=<token> scripts/pki/request-cert.sh <ca-url> <root-fingerprint> site-a-edge ~/efdi-edge-state/certs/efdi
```

`cert-renewer` renews when a third of the certificate's life is left and restarts the router. Check `<POD_STATE_DIR>/logs/cert-renewer.log`. An expired certificate needs a new token.

A CA shows its encrypted signing keys to whoever reaches it. A router that must not reach a CA renews at an efdi-join service instead: set `EFDI_RENEW_URLS` in `compose/.env` (addresses separated by spaces) and restart `cert-renewer`. The router makes a new key and sends the request to `<address>/certificate`. The service knows the router by its address, so an expired certificate is renewed too. The old certificate stays in use until a new one has passed the check. The first certificate still comes from the CA or as files.

## Firewall

Debian has no firewall by default. `bootstrap.sh`, `install.sh` and the Ansible playbook set one when there is none. After `scripts/edge.py`, on a router installed before this, or after a change of ports, run:

```bash
sudo python3 scripts/firewall.py --settings compose/.env
```

Only these come in, also after a restart: SSH from private networks and NetBird, the sensors, and the other edge routers (7447, not behind a T2). Other services on the machine become unreachable; add their ports at the end of the command, such as `tcp/443`. It changes nothing when your SSH session could not log in again; add `tcp/22@<your address>/32` then.

## CRL check

The router can refuse a revoked certificate. Set the mirrors in `compose/.env`, then run `scripts/update.sh`:

```
EFDI_CRL_MIRRORS="http://pki.example.org http://192.0.2.80"
```

- `scripts/install-crl-fetch.sh` installs the hourly `efdi-crl-fetch.timer`. It writes `<POD_STATE_DIR>/zenoh/tls/crl.pem`, checked against `ca-root.pem` (`EFDI_CRL_ROOT`). `EFDI_CRL_CAS` must name the CRLs of your CAs, for example `root:My-Root-CA ca1`.
  A router installed with the earlier built-in list keeps it: the update writes it into `compose/.env`.
- The router config gets `revocation_list` only while that file exists and is not empty.
- Empty `EFDI_CRL_MIRRORS` means no check. A native router (pod) has no CRL check.

`scripts/install-journald-cap.sh` limits the system journal (`EFDI_JOURNAL_MAX`, `EFDI_JOURNAL_RUNTIME_MAX`, `EFDI_JOURNAL_KEEP`; `--print` shows the file).

## Unattended install

`EFDI_INSTALL_UNATTENDED=1` reads every answer from the environment variable with the same name, or the default. A missing required value stops the install.

| Variable | Value |
|---|---|
| `EDGE_MODE` | `gateway` (default), `t2` or `standalone` |
| `UDP_INGRESS_PORT`, `EDGE_LOCAL_PORTS` | the data ports ([09](09-on-its-own.md)) |
| `EFDI_INSTALL_ACTION` | `reconfigure` or `cancel` for an existing install |
| `EFDI_INSTALL_CONNECT` | `yes` or `no` (join NetBird) |
| `EFDI_INSTALL_YES` | `1` accepts the final question |
| `NETBIRD_PEER_NAME`, `NETBIRD_SETUP_KEY`, `NETBIRD_MGMT_URL` | NetBird join |
| `EFDI_REPO_URL` | repository for the first clone |

Pass secrets at run time; do not store them. For many routers, use [Ansible](../ansible/README.md).

## One enrollment code (`bootstrap.sh`)

This makes a fresh Debian machine an edge with one code. You need a JWK provisioner `edge-enroll` on the CA, limited to `*-edge`, and a NetBird API token that can make setup keys.

1. Central, where `step` and the NetBird API work:
   ```bash
   scripts/pki/make-enroll-code.sh site-a-edge https://netbird.example.org EDGE https://ca.example.org:9000 <root-fingerprint> > code.txt
   ```
   It asks for the provisioner password and the API token (or reads `EFDI_ENROLL_PW_FILE`, `NETBIRD_API_TOKEN_FILE`). The code holds a single-use NetBird key and step-ca token, valid 24 h (`EFDI_ENROLL_TTL`). `EFDI_ENROLL_ALLOW=tcp/22,udp/50000,udp/50010` names the ports the firewall opens; the router listens on the UDP ones.
2. On the device: `sudo scripts/bootstrap.sh code.txt` (`--check` shows the plan only).

It sets an nftables firewall (inbound deny; 22/tcp and the sensor ports, default 50000/udp, from private ranges and NetBird; 7447/tcp from NetBird; `EFDI_BOOTSTRAP_ADMIN_CIDR` adds one SSH range), joins NetBird, puts the certificate in `<POD_STATE_DIR>/certs/efdi/` (default `~/efdi-edge-state`), and checks itself. `EFDI_BOOTSTRAP_INSTALL=1` also runs `install.sh`; it needs `ZENOH_FABRIC_ENDPOINT` and, under a gateway, `GATEWAY_WEBUI_URL`. The router then renews the certificate itself.

## Dependencies

`compose/requirements.lock` pins versions and SHA-256 hashes. Scripts install with `--require-hashes`. After editing requirements, run `tools/relock.sh` and commit; `tests/test_lock_fresh.py` checks this.

Problems: [04](04-troubleshooting.md).
