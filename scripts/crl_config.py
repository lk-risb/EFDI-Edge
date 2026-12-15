#!/usr/bin/env python3
"""Keeps transport.link.tls.revocation_list in an already-rendered edge router config in step with the CRL file.

zenohd 1.10.2-pq-crl refuses a revoked peer certificate when its config names a PEM file of CRLs (revocation_list), and does not start
when that file is missing. scripts/install-crl-fetch.sh keeps ${POD_STATE_DIR}/zenoh/tls/crl.pem fresh (only when EFDI_CRL_MIRRORS is
set), so this adds the line while that file exists and is not empty, and removes it otherwise. The path written is the one the router
reads: the folder of root_ca_certificate (/etc/zenoh/tls in the container, the state folder for a native router). install.sh renders the
config only once, so install.sh and update.sh both call this.

usage: crl_config.py <config.json5> [--crl <crl.pem>]   (default: tls/crl.pem beside the config)
exit 0 = already right, 10 = changed (a .bak-crl-<time> copy is written next to it), 2 = error
"""

import os
import re
import sys
import time

ROOT_CA = re.compile(r'^(?P<indent>[ \t]*)root_ca_certificate:\s*"(?P<path>[^"]+)"\s*,?[ \t]*$', re.M)
CLOSE_LINK = re.compile(r"^[ \t]*close_link_on_expiration:.*$", re.M)
REVOCATION = re.compile(r"^[ \t]*revocation_list:.*\n", re.M)


def patch(text: str, has_crl: bool) -> tuple[str, str]:
    """(new text, what changed: "" = nothing, "added", "removed"). ValueError when the config has no TLS block."""
    root = ROOT_CA.search(text)
    if not root:
        raise ValueError("no transport.link.tls root_ca_certificate in the config")
    line = '%srevocation_list: "%s",' % (root.group("indent"), os.path.join(os.path.dirname(root.group("path")), "crl.pem"))
    present = REVOCATION.search(text)
    if not has_crl:
        return (REVOCATION.sub("", text), "removed") if present else (text, "")
    if present:
        if present.group(0).rstrip("\n") == line:
            return text, ""
        text = REVOCATION.sub("", text)                       # a wrong path (the router moved between docker and native): rewrite it
    anchor = CLOSE_LINK.search(text, root.start()) or ROOT_CA.search(text)
    return text[:anchor.end()] + "\n" + line + text[anchor.end():], "added"


def main(argv: list[str]) -> int:
    if len(argv) not in (1, 3) or (len(argv) == 3 and argv[1] != "--crl") or not os.path.isfile(argv[0]):
        print("usage: crl_config.py <config.json5> [--crl <crl.pem>]", file=sys.stderr)
        return 2
    path = argv[0]
    crl = argv[2] if len(argv) == 3 else os.path.join(os.path.dirname(os.path.abspath(path)), "tls", "crl.pem")
    original = open(path, encoding="utf-8").read()
    try:
        patched, change = patch(original, os.path.isfile(crl) and os.path.getsize(crl) > 0)
    except ValueError as exc:
        print("crl_config.py: %s" % exc, file=sys.stderr)
        return 2
    if not change:
        return 0
    backup = "%s.bak-crl-%s" % (path, time.strftime("%Y%m%d-%H%M%S"))
    with open(backup, "w", encoding="utf-8") as fh:
        fh.write(original)
    with open(path, "w", encoding="utf-8") as fh:          # rewritten in place so the file keeps its owner and mode
        fh.write(patched)
    print("revocation_list %s, backup %s" % (change, backup))
    return 10


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
