#!/usr/bin/env python3
"""presence.py — declare Zenoh liveliness tokens for the pod's live feeds.

Panoscope (and any fabric inspection surface) draws a NODE from a liveliness
token, not from data traffic: a producer that is merely quiet looks the same as
one that died unless it declares presence.  This service is the pod's producer
side of that pattern — it declares one
token per running data service under the slot root:

    <NAMESPACE_PREFIX>/<PARTNER_NAMESPACE>/_meta/alive/<service>

The source of truth for "which feeds are live" is the launcher's pidfile dir
(the same files start.sh writes).  Each sweep declares a token for every service
whose pidfile names a live PID and withdraws the token for any that vanished, so
presence tracks real process liveness.  A hard crash of this process withdraws
every token for free — liveliness is tied to the session — and the supervisor
restarts it within its sweep interval.
"""

from __future__ import annotations

import json
import os
import time

from namespace_prefix import topic_root
from protocols.vendors.random.gateway import open_session

# The full data root (prefix/partner), the key space a parent router's ACL grants this router; the bare partner name is outside it.
SLOT = topic_root()
PID_DIR = os.path.join(os.environ.get("POD_STATE_DIR", os.path.join(os.path.dirname(__file__), "state")), ".pids")
SWEEP_SECONDS = int(os.environ.get("PRESENCE_SWEEP_SECONDS", "10"))

# Infrastructure processes are not data feeds; keep the node graph to producers.
_EXCLUDE = {"presence", "supervisor"}

# A scripts/edge.py router has no pid files: its supervisor writes the parts that run into one file. Nothing is probed with os.kill there,
# because on Windows signal 0 is Ctrl-C, not a question.
PARTS_FILE = os.environ.get("EDGE_PARTS_FILE")
PART_SERVICES = {"router": "zenoh", "data-ports": "edge-udp-ingress", "translate": "edge-translate", "commands": "edge-control", "presence": "presence"}


def parts_running(path: str) -> set[str]:
    """The parts of a scripts/edge.py router that run, under the names scripts/install.sh gives the same services."""
    try:
        with open(path, encoding="utf-8") as handle:
            return {PART_SERVICES.get(name, name) for name in json.load(handle)}
    except (OSError, ValueError):
        return set()


def _live_services() -> set[str]:
    """Names of services whose pidfile names a running process."""
    if PARTS_FILE:
        return parts_running(PARTS_FILE) - _EXCLUDE
    live = set()
    try:
        entries = os.listdir(PID_DIR)
    except FileNotFoundError:
        return live
    for entry in entries:
        if not entry.endswith(".pid"):
            continue
        name = entry[: -len(".pid")]
        if name in _EXCLUDE:
            continue
        try:
            pid = int(open(os.path.join(PID_DIR, entry)).read().strip())
            os.kill(pid, 0)  # signal 0 = liveness probe, sends nothing
        except (ValueError, OSError):
            continue
        live.add(name)
    return live


def main() -> None:
    if not SLOT:
        print("presence: PARTNER_NAMESPACE unset — no slot to announce, exiting", flush=True)
        return
    while True:
        try:
            session = open_session()
            break
        except Exception as exc:
            print("presence Zenoh connect failed: {} — retry in 10s".format(exc), flush=True)
            time.sleep(10)
    tokens: dict[str, object] = {}
    print("presence: announcing live feeds under {}/_meta/alive/*".format(SLOT), flush=True)
    try:
        while True:
            live = _live_services()
            for name in live - tokens.keys():
                key = "{}/_meta/alive/{}".format(SLOT, name)
                tokens[name] = session.liveliness().declare_token(key)
                print("presence: UP   {}".format(key), flush=True)
            for name in tokens.keys() - live:
                tokens.pop(name).undeclare()
                print("presence: DOWN {}/_meta/alive/{}".format(SLOT, name), flush=True)
            time.sleep(SWEEP_SECONDS)
    except KeyboardInterrupt:
        pass
    finally:
        for token in tokens.values():
            token.undeclare()
        session.close()


if __name__ == "__main__":
    main()
