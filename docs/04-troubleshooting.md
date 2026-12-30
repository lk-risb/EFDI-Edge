# 04 — Problems, update and rollback

Start with `scripts/health.sh` and `<POD_STATE_DIR>/logs/<service>.log`. A log above 100 MB (on a small disk: a fiftieth of it) is cut; `<service>.log.old` holds what was in it.

## Problems

| Symptom | Cause and fix |
|---|---|
| `no space left on device` during a pod build | Docker data is on the small flash. Move it ([05](05-edge-hardware.md)) |
| Docker, or another service, does not run after a restart, and its log has no error | An edge installed before v0.2.1: its firewall unit made a circle at boot. `sudo python3 scripts/firewall.py --add`, then `sudo systemctl start docker`. An update from v0.2.3 on does the first step |
| Pod build stops at `Ign:` lines | Build with `--network host` |
| Router never connects, no message | The host cannot resolve the endpoint name. Use the NetBird IP |
| `Address already in use` at Zenoh start | An old `zenohd` holds 7447. `ps -eo pid,args \| grep [z]enohd`, `kill <pid>`, `scripts/start.sh` |
| NetBird peer shows "Connecting", `No route to host` | Ping it once and retry. Check the peer name; it changes when the peer is added again |
| Certificate "not yet valid" | Clock is wrong. See below |
| `edge-udp-ingress` exits at start | `UDP_INGRESS_ALLOW_SOURCE` is empty, or `UDP_INGRESS_BIND` is not an address of this host |
| Datagram sent, nothing arrives | Sender is outside the allowed network, or it uses broadcast. Send to the bind address |
| Log says `not enrolled yet: dropped` | Add the router under **Edge routers** on the gateway's Config page. It opens with the gateway's first command, about 5 minutes later. No setting removes this |
| Gateway command refused as "stale" | Check the router clock |

## Clock after a power cut

A board without a battery clock starts in the past. Certificates then look not yet valid and signed commands are refused. Do not renew certificates for this.

- `edge-control` saves the time to `<POD_STATE_DIR>/last-known-time` every 5 minutes.
- `start.sh` moves a late clock forward to that time or to the commit time of the checkout. A container without `CAP_SYS_TIME` only warns.
- `EFDI_CLOCK_RESTORE=0` only warns. `EFDI_CLOCK_STRICT=1` refuses to start with a late clock.
- A saved time more than `EFDI_CLOCK_MAX_AHEAD_DAYS` (730) after the commit is ignored. Delete the file if a wrong time was saved.
- Check: `python3 compose/control/clock_guard.py check` (exit 3 when late).
- Set by hand: `date -u -s '2030-01-31 12:00:00'`, then `scripts/start.sh --restore`. NTP corrects the rest.

The gateway shows such a router as `clock-behind`.

## Update

```bash
scripts/update.sh                 # branch tip; shows changes and asks
scripts/update.sh --to v1.2.3     # a signed tag
scripts/update.sh --rollback      # the version before the last update
```

| Option | Does |
|---|---|
| `--yes` or `EFDI_UPDATE_YES=1` | no question |
| `--os` | also upgrade the OS after the code |
| `--os-only` | upgrade the OS only |
| `--force` | rebuild and restart although nothing changed |

- The update downloads everything first, while the old version runs. Then it stops the services, updates, restarts them and tests a Zenoh session. When the router or the services of the new version do not run, it goes back to the version before by itself and ends with an error. When only the health check finds something, such as a full disk, the new version stays.
- The router image is built only when there is none with its name; `--force` builds it again.
- `--rollback` needs no git server.
- A tag needs a signers file (`EFDI_ALLOWED_SIGNERS`, `<POD_STATE_DIR>/allowed_signers` or `<POD_STATE_DIR>/zenoh/allowed_signers`). There is no way to skip the check. The gateway sends this list to the router.
- Rollback moves code only, not data. It is refused if the checkout has commits that no remote has. Back up first ([06](06-standing-up-an-edge-router.md#backup)).
- The script never reboots. `/var/run/reboot-required` is reported.

## Private repository

Do not put a token in the URL. Run `update.sh` in a terminal; it asks for user name and a read-only token and keeps them in memory only. Without a terminal it stops. A gateway-started update gets the read credential from the gateway.

The program in `transformer/` comes from GitHub, without a login. If it cannot be fetched, nothing is stopped: run `update.sh` again, or `update.sh --rollback`. For a router that cannot reach GitHub, name your mirror once:

```bash
git config --global url."https://git.example.org/efdi/transformer.git".insteadOf https://github.com/lk-risb/transformer.git
```

For unattended updates without a gateway, use a separate read-only user with `git config --global credential.helper store`; the token is then stored in `~/.git-credentials`.

## Undo an install

`install.sh` first saves `compose/.env`, the Zenoh config, TLS files and certificates to `<POD_STATE_DIR>/backups/install-<time>/` (5 kept).

```bash
scripts/restore-install.sh              # list
scripts/restore-install.sh <backup-dir> # restore
```

## Releases

`tools/release.sh [major|minor|patch] [--yes] [--dry-run]` makes a signed tag and pushes it. Run it on your own machine; the signing key stays there. The script prints the `allowed_signers` line. It pushes to `git config remote.pushDefault` (else `origin`) and runs the tests with `.venv/bin/python` when it exists: `uv venv .venv && uv pip install -p .venv -r compose/requirements.txt -r compose/requirements-translate.txt pytest pyyaml`.
