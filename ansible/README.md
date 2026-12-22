# Ansible: install edge routers

Debian machines with SSH and `sudo`. Try one first.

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
- Keep `group_vars` beside the inventory file.
- A second run changes nothing that is correct. `-e efdi_reinstall=true` runs the installer again.
- A cloned machine keeps its old NetBird identity and fails the join check. Run `sudo netbird down`, remove `/etc/netbird/config.json`, run the play again.
