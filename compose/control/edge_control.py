#!/usr/bin/env python3
"""edge_control.py — obey signed commands from the gateway over Zenoh.

Subscribes to <topic root>/ctl/cmd (NAMESPACE_PREFIX/PARTNER_NAMESPACE, e.g. XX/UNIT/SITE-A-EDGE). A command runs only if signed_command.verify() accepts it: signed by a
certificate that chains to the EFDI CA root and names one of EDGE_CONTROL_SIGNERS, addressed to this router,
fresh, and with a counter above the last one accepted (kept in POD_STATE_DIR/edge-control.counter).
Accepted actions are a fixed list, nothing is run from the payload:
  status                 report the services that are running, plus the version, clock, certificate end, disk and whether edge-translate is on
  restart <service>     stop and start one of the pod's own services (never zenoh or edge-control itself)
Every outcome, accepted or refused, goes to <topic root>/ctl/status as JSON and to the log.

Env:
  EDGE_CONTROL_SIGNERS   comma list of signer names to obey (default EFDI_PARENT_NAMESPACE, else gateway1)
  EDGE_CONTROL_ROOT      CA root PEM (default $EFDI_CERT_DIR/efdi-ca-root.pem)
The service does not start without a readable root.
"""

import json
import os
import re
import shutil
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
RESTARTABLE = {"admin-control", "cert-renewer", "presence", "supervisor", "router-watchdog", "edge-udp-ingress", "edge-translate"}

# What the gateway may change in this router's compose/.env, and nothing else: no addresses, ports, certificates, credentials or ACLs.
# key -> (kind, low, high, service to restart afterwards). A command naming any other key, or a bad value, is refused as a whole.
ENV_FILE = os.path.join(SCRIPTS, "..", "compose", ".env")
CONFIGURABLE = {
    "EDGE_TRANSLATE": ("flag", 0, 1, "edge-translate"),
    "EDGE_TRANSLATE_CATEGORIES": ("categories", 1, 255, "edge-translate"),
    "EDGE_BUFFER_SAMPLES": ("int", 0, 100000, "edge-udp-ingress"),
}


def valid_setting(key: str, value) -> str | None:
    """The cleaned value for an allowed key, or None when the key is not allowed or the value is not acceptable."""
    if key not in CONFIGURABLE or not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    kind, low, high, _ = CONFIGURABLE[key]
    text = str(value).strip()
    try:
        if kind == "flag":
            return text if text in ("0", "1") else None
        if kind == "int":
            return text if low <= int(text) <= high and text.isdigit() else None
        if kind == "categories":
            numbers = [int(x) for x in text.split(",")]
            return ",".join(str(n) for n in numbers) if numbers and all(low <= n <= high for n in numbers) else None
    except ValueError:
        return None
    return None


def read_env(path: str | None = None) -> dict[str, str]:
    """Current value of each configurable key as written in the .env file (what the next start will use); missing keys are left out."""
    values = {}
    try:
        for line in open(path or ENV_FILE, encoding="utf-8").read().splitlines():
            key, _, value = line.partition("=")
            if key.strip() in CONFIGURABLE and not line.lstrip().startswith("#"):
                values[key.strip()] = re.split(r"\s+#", value, maxsplit=1)[0].strip()
    except OSError:
        pass
    return values


def apply_settings(settings: dict, path: str | None = None) -> dict:
    """Validate every setting first; only then rewrite .env (a .bak-edge-control copy is kept, the write is atomic). Never restarts anything."""
    path = path or ENV_FILE
    if not isinstance(settings, dict) or not settings:
        return {"ok": False, "error": "config needs a non-empty 'set' object"}
    clean, refused = {}, []
    for key, value in settings.items():
        cleaned = valid_setting(key, value)
        if cleaned is None:
            refused.append(key)
        else:
            clean[key] = cleaned
    if refused:
        return {"ok": False, "error": "not allowed or not valid: {}".format(", ".join(sorted(str(k) for k in refused))), "allowed": sorted(CONFIGURABLE)}
    try:
        lines = open(path, encoding="utf-8").read().splitlines() if os.path.exists(path) else []
    except OSError as exc:
        return {"ok": False, "error": "cannot read .env: {}".format(exc)}
    if os.path.exists(path):
        shutil.copy2(path, path + ".bak-edge-control")
    done = set()
    for index, line in enumerate(lines):
        key = line.lstrip("# ").partition("=")[0].strip()
        if key in clean and key not in done:
            lines[index] = "{}={}".format(key, clean[key])
            done.add(key)
    lines += ["{}={}".format(k, v) for k, v in clean.items() if k not in done]
    tmp = path + ".tmp-edge-control"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    os.replace(tmp, path)
    return {"ok": True, "applied": clean, "restart": sorted({CONFIGURABLE[k][3] for k in clean}), "note": "written to .env; restart the listed services to use it"}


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
    """Run one of the pod's scripts without a terminal: nothing may wait for an answer, and a hang or a missing script is an
    answer too (the caller always publishes one)."""
    try:
        result = subprocess.run([os.path.join(SCRIPTS, args[0]), *args[1:]], capture_output=True, text=True, timeout=120,
                                stdin=subprocess.DEVNULL, env={**os.environ, "EFDI_NONINTERACTIVE": "1"})
    except (subprocess.TimeoutExpired, OSError) as exc:
        return False, "{}: {}".format(type(exc).__name__, exc)[-500:]
    return result.returncode == 0, (result.stdout + result.stderr)[-500:]


def facts() -> dict:
    """What the gateway needs to know about this router besides which services run; any item that cannot be read is None."""
    out: dict = {"now": int(time.time()), "edge_translate": os.environ.get("EDGE_TRANSLATE") == "1"}
    try:
        out["version"] = subprocess.run(["git", "describe", "--tags", "--always"], cwd=os.path.join(SCRIPTS, ".."), capture_output=True,
                                        text=True, timeout=10, stdin=subprocess.DEVNULL).stdout.strip() or None
    except (subprocess.TimeoutExpired, OSError):
        out["version"] = None
    try:
        from cryptography import x509
        name = os.environ.get("PARTNER_NAMESPACE", "")
        certificate = x509.load_pem_x509_certificate(open(os.path.join(os.environ.get("EFDI_CERT_DIR", ""), name + "-cert.pem"), "rb").read())
        out["cert_not_after"] = certificate.not_valid_after_utc.isoformat()
    except (OSError, ValueError, ImportError):
        out["cert_not_after"] = None
    try:
        out["disk_free_mb"] = shutil.disk_usage(STATE).free // 1_048_576
    except OSError:
        out["disk_free_mb"] = None
    return out


def execute(payload: dict) -> dict:
    action, args = payload["action"], payload.get("args") or {}
    if action == "status":
        return {"ok": True, "running": running(), "config": read_env(), **facts()}
    if action == "restart":
        service = args.get("service") if isinstance(args, dict) else None
        if service not in RESTARTABLE:
            return {"ok": False, "error": "service not restartable: {!r}".format(service)}
        stopped, _ = run_script("stop.sh", service)
        started, tail = run_script("start.sh", "--restore")      # the remembered selection, no prompts
        return {"ok": stopped and started, "service": service, "output": tail}
    if action == "config":
        return apply_settings(args.get("set") if isinstance(args, dict) else None)
    return {"ok": False, "error": "unknown action: {!r}".format(action)}


def handle(raw: bytes, root_pem: bytes, now: float | None = None) -> dict:
    """Verify and execute one command; returns the status record to publish."""
    try:
        payload = verify(raw, root_pem=root_pem, signers=SIGNERS, target=SLOT, last_counter=read_counter(), now=now)
    except CommandError as exc:
        return {"ok": False, "refused": str(exc)}
    write_counter(payload["counter"])    # before running, so a crash mid-command cannot replay it
    try:
        record = execute(payload)
    except Exception as exc:  # noqa: BLE001 — the gateway must always get an answer
        record = {"ok": False, "error": "{}: {}".format(type(exc).__name__, exc)[:300]}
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
