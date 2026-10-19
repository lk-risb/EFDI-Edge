#!/usr/bin/env python3
"""edge_control.py — obey signed commands from the gateway over Zenoh.

Subscribes to <topic root>/ctl/cmd (NAMESPACE_PREFIX/PARTNER_NAMESPACE, e.g. XX/UNIT/SITE-A-EDGE). A command runs only if signed_command.verify() accepts it: signed by a
certificate that chains to the EFDI CA root and names one of EDGE_CONTROL_SIGNERS, addressed to this router,
fresh, and with a counter above the last one accepted (kept in POD_STATE_DIR/edge-control.counter).
Accepted actions are a fixed list, nothing is run from the payload:
  status                 report the services that are running
  restart <service>     stop and start one of the pod's own services (never zenoh or edge-control itself)
Every outcome, accepted or refused, goes to <topic root>/ctl/status as JSON and to the log.

Env:
  EDGE_CONTROL_SIGNERS   comma list of signer names to obey (default EFDI_PARENT_NAMESPACE, else gateway1)
  EDGE_CONTROL_ROOT      CA root PEM (default $EFDI_CERT_DIR/efdi-ca-root.pem)
The service does not start without a readable root.
"""

import json
import os
import subprocess
import time

from namespace_prefix import topic_root
from signed_command import CommandError, verify

SLOT = topic_root()    # the full data root (prefix/partner), the key space the gateway's ACL grants this router
STATE = os.environ.get("POD_STATE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "state"))
PID_DIR = os.path.join(STATE, ".pids")
COUNTER_FILE = os.path.join(STATE, "edge-control.counter")
SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts")
ROOT_PATH = os.environ.get("EDGE_CONTROL_ROOT") or os.path.join(os.environ.get("EFDI_CERT_DIR", ""), "efdi-ca-root.pem")
SIGNERS = {s.strip() for s in (os.environ.get("EDGE_CONTROL_SIGNERS") or os.environ.get("EFDI_PARENT_NAMESPACE") or "gateway1").split(",") if s.strip()}
# zenoh is the link the command arrived on; edge-control is this process.
RESTARTABLE = {"admin-control", "cert-renewer", "presence", "supervisor", "router-watchdog", "edge-udp-ingress"}


def read_counter() -> int:
    try:
        return int(open(COUNTER_FILE).read().strip())
    except (OSError, ValueError):
        return 0


def write_counter(value: int) -> None:
    os.makedirs(STATE, exist_ok=True)
    tmp = COUNTER_FILE + ".tmp"
    with open(tmp, "w") as fh:
        fh.write(str(value))
    os.replace(tmp, COUNTER_FILE)


def running() -> list[str]:
    names = []
    try:
        entries = os.listdir(PID_DIR)
    except OSError:
        return names
    for entry in sorted(entries):
        if entry.endswith(".pid"):
            try:
                os.kill(int(open(os.path.join(PID_DIR, entry)).read().strip()), 0)
                names.append(entry[:-4])
            except (OSError, ValueError):
                pass
    return names


def run_script(*args: str) -> tuple[bool, str]:
    result = subprocess.run([os.path.join(SCRIPTS, args[0]), *args[1:]], capture_output=True, text=True, timeout=120)
    return result.returncode == 0, (result.stdout + result.stderr)[-500:]


def execute(payload: dict) -> dict:
    action, args = payload["action"], payload.get("args") or {}
    if action == "status":
        return {"ok": True, "running": running()}
    if action == "restart":
        service = args.get("service") if isinstance(args, dict) else None
        if service not in RESTARTABLE:
            return {"ok": False, "error": "service not restartable: {!r}".format(service)}
        stopped, _ = run_script("stop.sh", service)
        started, tail = run_script("start.sh")
        return {"ok": stopped and started, "service": service, "output": tail}
    return {"ok": False, "error": "unknown action: {!r}".format(action)}


def handle(raw: bytes, root_pem: bytes, now: float | None = None) -> dict:
    """Verify and execute one command; returns the status record to publish."""
    try:
        payload = verify(raw, root_pem=root_pem, signers=SIGNERS, target=SLOT, last_counter=read_counter(), now=now)
    except CommandError as exc:
        return {"ok": False, "refused": str(exc)}
    write_counter(payload["counter"])    # before running, so a crash mid-command cannot replay it
    record = execute(payload)
    record.update(action=payload["action"], counter=payload["counter"])
    return record


def main() -> None:
    from protocols.gateway import open_session, payload_bytes, subscribe
    if not SLOT:
        print("edge-control: PARTNER_NAMESPACE unset — nothing to listen on, exiting", flush=True)
        return
    try:
        root_pem = open(ROOT_PATH, "rb").read()
    except OSError as exc:
        print("edge-control: cannot read CA root {} ({}) — exiting".format(ROOT_PATH, exc), flush=True)
        return
    while True:
        try:
            session = open_session()
            break
        except Exception as exc:
            print("edge-control Zenoh connect failed: {} — retry in 10s".format(exc), flush=True)
            time.sleep(10)
    status = session.declare_publisher("{}/ctl/status".format(SLOT))

    def on_command(sample):
        record = handle(payload_bytes(sample), root_pem)
        record["at"] = int(time.time())
        print("edge-control: {}".format(json.dumps(record)), flush=True)
        status.put(json.dumps(record).encode())

    subscribe(session, "{}/ctl/cmd".format(SLOT), on_command)
    print("edge-control: obeying {} on {}/ctl/cmd".format(sorted(SIGNERS), SLOT), flush=True)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
