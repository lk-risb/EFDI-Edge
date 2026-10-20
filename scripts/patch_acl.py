#!/usr/bin/env python3
"""Adds the three liveliness message types to an already-rendered router config whose pod-firstparty / pod-inbound rules lack them.

Zenoh treats liveliness (liveliness_token, declare_liveliness_subscriber, liveliness_query) as separate ACL message types, so a router
rendered from an older template drops this router's presence tokens even when the data rules allow everything. install.sh renders the
config only once, so update.sh calls this to bring an existing router up to date.

usage: patch_acl.py <config.json5>   exit 0 = already fine, 10 = patched (a .bak-liveliness-<time> copy is written next to it), 2 = error
"""

import os
import re
import sys
import time

TYPES = ("liveliness_token", "declare_liveliness_subscriber", "liveliness_query")
RULES = ("pod-firstparty", "pod-inbound")
MESSAGES = re.compile(r"(messages:\s*\[)([^\]]*)(\])")


def patch(text: str) -> tuple[str, int]:
    """(new text, number of rules changed)."""
    changed = 0
    out, position = [], 0
    for rule in RULES:
        match = re.search(r'id:\s*"%s"' % re.escape(rule), text[position:])
        if not match:
            continue
        start = position + match.end()
        messages = MESSAGES.search(text, start)
        if not messages:
            continue
        body = messages.group(2)
        if "declare_subscriber" not in body or all(t in body for t in TYPES):
            continue
        missing = ", ".join('"%s"' % t for t in TYPES if t not in body)
        text = text[:messages.start(2)] + body.rstrip() + ", " + missing + text[messages.end(2):]
        changed += 1
    return text, changed


def main() -> int:
    if len(sys.argv) != 2 or not os.path.isfile(sys.argv[1]):
        print("usage: patch_acl.py <config.json5>", file=sys.stderr)
        return 2
    path = sys.argv[1]
    original = open(path, encoding="utf-8").read()
    patched, changed = patch(original)
    if not changed:
        return 0
    backup = "%s.bak-liveliness-%s" % (path, time.strftime("%Y%m%d-%H%M%S"))
    with open(backup, "w", encoding="utf-8") as fh:
        fh.write(original)
    with open(path, "w", encoding="utf-8") as fh:          # rewritten in place so the file keeps its owner and mode
        fh.write(patched)
    print("%d rule(s) patched, backup %s" % (changed, backup))
    return 10


if __name__ == "__main__":
    sys.exit(main())
