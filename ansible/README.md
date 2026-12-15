# Ansible: stand up edge routers

One inventory file, one command. Debian machines (x86 or ARM 64-bit) with SSH and `sudo`. Not yet run against a real machine (only syntax-checked and listed), so try it on **one** router first.

## Once, on your workstation
```bash
cd ansible
uv tool install ansible-core            # or: pipx install ansible-core
cp inventory/hosts.example.yml inventory/hosts.yml           # one line per router; names end in -edge
cp inventory/group_vars/edges/vault.example.yml inventory/group_vars/edges/vault.yml
```
Fill in `vault.yml` (NetBird setup key, a read-only Forgejo token), then `ansible-vault encrypt inventory/group_vars/edges/vault.yml`. Put your site's values (gateway WebUI URL and fabric endpoint, step-ca URL and root fingerprint, NetBird management URL, repository URL) in `inventory/group_vars/edges/site.yml`: Ansible reads it after `main.yml`, whose values are neutral defaults.

## For each batch of routers
1. **Tokens (the CA holder, on `ca1`).** Put the batch's names in a file, then:
   ```bash
   scripts/pki/make-fleet-tokens.sh https://ca1.example.org:9000 '<root CA fingerprint>' names.txt > tokens.yml
   ```
   It asks the provisioner password once (hidden). Paste the `vault_step_tokens:` block into `vault.yml`, re-encrypt. Tokens last about 5 minutes and work once, so do step 2 straight after, and make them **per batch**, not for the whole fleet. `EFDI_TOKEN_TTL=30m` before the script asks for a longer life: the step CLI supports it, but I have **not** verified that step-ca accepts a long-lived token, so test one router and see how long its token really stays valid before relying on it.
2. **Run.**
   ```bash
   ansible-playbook playbooks/edge.yml --ask-vault-pass            # all routers, 10 at a time
   ansible-playbook playbooks/edge.yml --limit 01-edge-name        # one router
   ansible-playbook playbooks/edge.yml -e efdi_batch=5             # smaller batches (a batch failing over 20% stops the rollout)
   ansible-playbook playbooks/edge.yml --check --diff              # what it would change
   ```
3. **Look.** `ansible-playbook playbooks/fleet-status.yml` (read-only: version, clock, certificate end, disk, containers). Then add each router under **Edge routers** on the gateway's Config page.

## What it does, per router
System update and upgrade, base packages, hostname, clock sync (chrony), NetBird join, Docker, checkout of EFDI-Edge (the token goes in an HTTP header through the environment, never in a URL or process list), the **certificate from the step-ca with that router's own token** (the private key is made on the router and never leaves; `cert-renewer` renews it), the unattended installer, and checks (NetBird address, clock in sync, containers up).

## Layout note
Shared settings are in `inventory/group_vars/` on purpose: Ansible reads `group_vars` only from beside the inventory file or the playbook, not from the project root (found when the pack was first run on a VM, 2026-11-06).

## Rules
- Secrets only in the vault; every task that touches one has `no_log`. The playbooks never ask for or store the provisioner password.
- Idempotent: run it again and nothing already right changes. To re-run the installer on a router that has one, add `-e efdi_reinstall=true`.
- The name is the certificate's name and must end in `-edge` (the gateway's ACL rule).

## Identity check after the NetBird join

The `netbird` role does not trust "wt0 has an address". After the join step it reads `netbird status` and fails the host unless management is connected and the FQDN starts with the inventory name. A machine that already had a NetBird identity (cloned RutOS backup, reused hardware) skips the join and would otherwise stay on its old name and groups with no error. Fix on that host: `sudo netbird down`, remove `/etc/netbird/config.json`, run the play again.
