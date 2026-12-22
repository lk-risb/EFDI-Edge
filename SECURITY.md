# Security Policy

## Supported Versions

This repo doesn't tag releases — `main` is the only supported branch.
Security fixes land there; there is nothing older to backport to.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Use GitHub Security Advisories on this repository to report privately —
this keeps the report confidential until a fix ships.

Include, where possible:
- Affected component (the Zenoh router config, `edge-control`, an
  enrollment/PKI script, `start.sh`/deployment scripts)
- Steps to reproduce
- Impact (what an attacker could actually do — e.g. cross-namespace
  publish, credential exposure, remote-control auth bypass)

You should receive an acknowledgement within a few days. There's no fixed
SLA — this is a small, partner-operated project — but reports are taken
seriously and fixes are prioritized by severity.

## Scope

This repo covers the Zenoh router deployment (`compose/docker-compose.yml`),
the local control plane (`compose/control/`), the PKI enrollment/renewal
scripts (`scripts/pki/`), and the `start.sh`/`stop.sh`/`install.sh`
scripts. It does not cover vulnerabilities in upstream dependencies (Zenoh
itself, Docker) or in the gateway's console: report those to their own projects.

## Notes for Reviewers

- Transport is mutual TLS between this router and the fabric; this router
  is ACL-scoped to write only within its assigned namespace
  (`<PARTNER_NAMESPACE>/**`) — publishes outside it are silently denied
  by the router.
- Certificates are never committed (`compose/certs/`, `compose/.env` are
  gitignored) and are mounted read-only into the container that needs them.
- Private keys never leave this box during enrollment
  (`scripts/pki/enroll-router.sh` generates them locally and sends only
  CSRs to the parent).
- Nothing on the router listens for commands on a port. The gateway sends signed commands
  over the fabric to `edge-control`, which checks the signature and its own list of actions.
- Services that read data from outside (`edge-udp-ingress`, `edge-translate`) and `presence` start through `scripts/confine.sh`:
  no Docker, no `sudo`, no keys, a read-only disk. See `docs/06-standing-up-an-edge-router.md`.
