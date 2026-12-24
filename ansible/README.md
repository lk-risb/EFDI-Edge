# Ansible: install edge routers

Debian machines with SSH and `sudo`. Try one first. Windows and macOS routers are installed with `scripts/edge.py` by hand.

Ansible installs. Signed releases update: a run changes no code on a router that is installed.

## Once

```bash
cd ansible
uv tool install ansible-core            # or: pipx install ansible-core
cp inventory/hosts.example.yml inventory/hosts.yml        # one line per router, names end in -edge
cp inventory/group_vars/edges/vault.example.yml inventory/group_vars/edges/vault.yml
```

- Fill in `vault.yml` (NetBird setup key, read-only git token). Then run `ansible-vault encrypt inventory/group_vars/edges/vault.yml`.
- Put your values (gateway URL and endpoint, step-ca URL and fingerprint, NetBird URL, repository URL) in `inventory/group_vars/edges/site.yml`. It overrides the defaults in `main.yml`.

## For each batch

1. On the machine of the CA password holder, put the batch's names in a file and make the tokens:
   ```bash
   scripts/pki/make-fleet-tokens.sh https://ca.example.org:9000 '<root CA fingerprint>' names.txt > tokens.yml
   ```
   Paste the block into `vault.yml` and encrypt again. A token works once, for a few minutes (`EFDI_TOKEN_TTL` asks for longer).
2. Run:
   ```bash
   ansible-playbook playbooks/edge.yml --ask-vault-pass                        # all routers, 10 at a time
   ansible-playbook playbooks/edge.yml --limit SITE-A-01-edge --ask-vault-pass # one router
   ansible-playbook playbooks/edge.yml -e efdi_batch=5 --ask-vault-pass        # batch size; over 20 % failures stops
   ```
3. Check with `ansible-playbook playbooks/fleet-status.yml` (read only). Then add each router under **Edge routers** on the gateway's Config page.

## Notes

- It upgrades the system, joins NetBird, installs Docker and EFDI-Edge, gets the certificate (the key stays on the router) and checks the result.
- It sets the firewall of a new router: only SSH, the sensor ports from `efdi_udp_allow_source`, and 7447 from NetBird come in. SSH is open to private networks and NetBird; `efdi_admin_networks: 203.0.113.7/32` adds others. An installed router keeps what it has: run `scripts/firewall.py` there ([03](../docs/03-bootstrap-and-install.md)).
- Routers do not learn of each other from the inventory. The gateway joins the ones it approved into the mesh. Each has a certificate of its own.
- Keep `group_vars` beside the inventory file.
- A second run changes no code on an installed router. `-e efdi_reinstall=true` runs the installer again. Use it too after an install that stopped half way.
- `--check`: on an installed router it shows what a run would change. On a new machine it only shows that the machine is reachable.
- A full system upgrade happens only with `-e edge_os_full_upgrade=true`.
- Behind a T2: give the host `efdi_join_file: <path on your machine>` (the join file of the T2), `efdi_udp_bind` and `efdi_udp_allow_source`. No NetBird, Docker or step-ca token is used. Run the play soon after the T2's `add-edge.sh`: the token in the file expires.
- Your own inventory script can replace `inventory/hosts.yml`: `ansible-playbook -i <your script> playbooks/edge.yml --limit NAME-edge`.
- A cloned machine keeps its old NetBird identity and fails the join check. Run `sudo netbird down`, remove `/etc/netbird/config.json`, run the play again.
