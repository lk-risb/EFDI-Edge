#!/usr/bin/env python3
"""Edge-to-edge mesh in the router config: dial the other edge routers and let them (and only them) exchange chosen keys.

The mesh is a plain Zenoh router-to-router link, not a relay: nothing is re-keyed or tagged, so a sample keeps its own key and Zenoh's
routing delivers it once per subscriber, with no loop. Three managed pieces sit between `mesh-*-begin/end` markers and are rebuilt on every run:
the extra `connect` endpoints, a rule `pod-mesh` (the chosen keys, both directions) and a subject `mesh-peers` (those certificate names only).
Everything else in the file is untouched. With no peers the markers and pieces are removed again (dormant).

usage: mesh_config.py <config.json5> [--state mesh.json] [--peers "name-edge=tls/host:7447,other-edge"] [--keys "prefix/a/**,prefix/b/**"] [--upstream "gateway1"]
  a peer is a certificate name ending in -edge, optionally `=endpoint` (this router dials it; without it the peer dials this router)
  --upstream: certificate names of the gateway(s) this router dials. With it the router also carries the mesh keys UP to them (send-only: they get
  `pod-mesh-up-out`, the gateway's subscriptions and queries come in; nothing else may come down), so data an edge relays for a peer whose own link to
  the gateway is down still reaches it. The gateway must allow that too (its Config field "Edge mesh relay").
  keys are what is shared; `**` alone, `@` keys and quotes are refused. Peers without keys are refused.
exit 0 = nothing changed, 10 = patched (a .bak-mesh-<time> copy is written next to the file), 2 = error.
The edge link up to the gateway stays send-only: the gateway's own rules decide that, and a mesh key outside this edge's root is refused there.
"""
import argparse
import os
import re
import sys
import time

NAME = re.compile(r"^[A-Za-z0-9._]+(-[A-Za-z0-9._]+)*-edge$", re.IGNORECASE)
ENDPOINT = re.compile(r"^(tls|quic)/[A-Za-z0-9.\-\[\]:]+:[0-9]{1,5}$")
KEY = re.compile(r"^[A-Za-z0-9._\-/*$]+$")
MESSAGES = '"put", "delete", "declare_subscriber", "query", "declare_queryable", "reply", "liveliness_token", "declare_liveliness_subscriber", "liveliness_query"'


def parse(peers: str, keys: str, upstream: str = "", gateways: str = "") -> tuple[list, list, list, list]:
    names, endpoints = [], []
    for item in (p.strip() for p in peers.split(",") if p.strip()):
        name, _, endpoint = item.partition("=")
        name, endpoint = name.strip(), endpoint.strip()
        if not NAME.match(name):
            raise ValueError("peer name %r must be a certificate name ending in -edge" % name)
        if endpoint and not ENDPOINT.match(endpoint):
            raise ValueError("peer endpoint %r must look like tls/host:7447" % endpoint)
        names.append(name)
        if endpoint:
            endpoints.append(endpoint)
    shared = [k.strip() for k in keys.split(",") if k.strip()]
    for key in shared:
        if not KEY.match(key) or key.startswith(("@", "/")) or key in ("**", "*") or "//" in key:
            raise ValueError("mesh key %r is not allowed" % key)
    for endpoint in (g.strip() for g in gateways.split(",") if g.strip()):      # the other gateways: dialled too, so no single gateway is a single point
        if not ENDPOINT.match(endpoint):
            raise ValueError("gateway endpoint %r must look like tls/host:7447" % endpoint)
        if endpoint not in endpoints:
            endpoints.append(endpoint)
    ups = []
    for name in (u.strip() for u in upstream.split(",") if u.strip()):
        if not re.match(r"^[A-Za-z0-9._-]+$", name):
            raise ValueError("upstream certificate name %r is not allowed" % name)
        ups.append(name)
    if (names or ups or endpoints) and not shared:
        raise ValueError("mesh peers need at least one key to share (--keys)")
    return sorted(set(names)), endpoints, shared, sorted(set(ups))


def _block(text: str, name: str, anchor: str, body: str) -> str:
    """Replace the `// mesh-<name>-begin ... end` block (or drop it when body is empty) and put the new one before the anchor."""
    text = re.sub(r"\n[ \t]*// mesh-%s-begin.*?// mesh-%s-end[^\n]*" % (name, name), "", text, flags=re.S)
    if not body:
        return text
    found = re.search(anchor, text)
    if not found:
        raise ValueError("config layout not recognised (no %s)" % name)
    block = "\n        // mesh-%s-begin\n%s\n        // mesh-%s-end" % (name, body, name)
    return text[:found.start()] + block + text[found.start():]


def patch(text: str, names: list, endpoints: list, keys: list, upstream: list | None = None) -> str:
    upstream = upstream or []
    found = re.search(r"(connect:\s*\{\s*endpoints:\s*\[)(.*?)(\])", text, re.S)
    if not found:
        raise ValueError("config layout not recognised (no connect endpoints)")
    base = re.sub(r"\s*/\*mesh-begin\*/.*?/\*mesh-end\*/", "", found.group(2), flags=re.S).strip().rstrip(",").strip()
    endpoints = [e for e in endpoints if '"%s"' % e not in base]          # the gateway this router already dials is not listed twice
    if endpoints:
        mesh = "/*mesh-begin*/ " + ", ".join('"%s"' % e for e in endpoints) + ", /*mesh-end*/"
        inner = (base + ", " if base else "") + mesh
    else:
        inner = base
    text = text[:found.start(2)] + inner + text[found.end(2):]
    key_list = ", ".join('"%s", "%s/@adv/**"' % (k, k.rstrip("*").rstrip("/")) if k.endswith("/**") else '"%s"' % k for k in keys)
    rule = ('        {\n          id: "pod-mesh",\n          messages: [%s],\n          flows: ["egress", "ingress"],\n'
            '          permission: "allow",\n          key_exprs: [%s],\n        },' % (MESSAGES, key_list))
    subject = ('        {\n          id: "mesh-peers",\n          link_protocols: ["tls"],\n'
               '          cert_common_names: [%s],\n        },' % ", ".join('"%s"' % n for n in names))
    policy = '      { rules: ["pod-mesh"], subjects: ["mesh-peers"] },'
    on = bool(names)
    up_rules = ('        {\n          id: "pod-mesh-up-out",\n          messages: ["put", "delete", "liveliness_token", "declare_queryable", "reply"],\n'
                '          flows: ["egress"],\n          permission: "allow",\n          key_exprs: [%s],\n        },\n'
                '        {\n          id: "pod-mesh-up-in",\n          messages: ["declare_subscriber", "query", "declare_liveliness_subscriber", "liveliness_query"],\n'
                '          flows: ["ingress"],\n          permission: "allow",\n          key_exprs: [%s],\n        },' % (key_list, key_list))
    up_subject = ('        {\n          id: "mesh-upstream",\n          link_protocols: ["tls"],\n'
                  '          cert_common_names: [%s],\n        },' % ", ".join('"%s"' % n for n in upstream))
    up_policy = '      { rules: ["pod-mesh-up-out", "pod-mesh-up-in"], subjects: ["mesh-upstream"] },'
    ups = bool(upstream)
    text = _block(text, "rule", r"\n    \],\n    subjects: \[", rule if on else "")
    text = _block(text, "uprule", r"\n    \],\n    subjects: \[", up_rules if ups else "")
    text = _block(text, "subject", r"\n    \],\n    policies: \[", subject if on else "")
    text = _block(text, "upsubject", r"\n    \],\n    policies: \[", up_subject if ups else "")
    text = _block(text, "policy", r"\n    \],\n  \},\n\}\s*$", policy if on else "")
    return _block(text, "uppolicy", r"\n    \],\n  \},\n\}\s*$", up_policy if ups else "")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("config")
    parser.add_argument("--peers", default=os.environ.get("EDGE_MESH_PEERS", ""))
    parser.add_argument("--keys", default=os.environ.get("EDGE_MESH_KEYS", ""))
    parser.add_argument("--upstream", default=os.environ.get("EDGE_MESH_UPSTREAM", ""))
    parser.add_argument("--gateways", default=os.environ.get("EDGE_MESH_GATEWAYS", ""), help="Zenoh endpoints of every gateway, comma separated")
    parser.add_argument("--state", default="", help="mesh.json written by the router's fleet-intent pull; used when no --peers is given")
    args = parser.parse_args()
    if not os.path.isfile(args.config):
        print("no such config: %s" % args.config, file=sys.stderr)
        return 2
    if args.state and not args.peers and os.path.isfile(args.state):
        import json
        try:
            with open(args.state, encoding="utf-8") as handle:
                saved = json.load(handle)
            args.peers, args.keys, args.upstream, args.gateways = str(saved["peers"]), str(saved["keys"]), str(saved["upstream"]), str(saved.get("gateways", ""))
        except (OSError, ValueError, KeyError):
            print("unreadable %s" % args.state, file=sys.stderr)
            return 2
    try:
        names, endpoints, keys, upstream = parse(args.peers, args.keys, args.upstream, args.gateways)
        original = open(args.config, encoding="utf-8").read()
        patched = patch(original, names, endpoints, keys, upstream)
    except ValueError as err:
        print(err, file=sys.stderr)
        return 2
    if patched == original:
        return 0
    backup = "%s.bak-mesh-%s" % (args.config, time.strftime("%Y%m%d-%H%M%S"))
    with open(backup, "w", encoding="utf-8") as fh:
        fh.write(original)
    with open(args.config, "w", encoding="utf-8") as fh:
        fh.write(patched)
    print("mesh: %d peer(s), %d upstream, %d key(s), backup %s" % (len(names), len(upstream), len(keys), backup))
    return 10


if __name__ == "__main__":
    sys.exit(main())
