#!/usr/bin/env python3
"""edge_control.py — obey signed commands from the gateway over Zenoh.

Subscribes to <topic root>/ctl/cmd (NAMESPACE_PREFIX/PARTNER_NAMESPACE, e.g. XX/UNIT/SITE-A-EDGE). A command runs only if signed_command.verify() accepts it: signed by a
certificate that chains to the EFDI CA root and names one of EDGE_CONTROL_SIGNERS, addressed to this router,
fresh, and with a counter above the last one accepted (kept in POD_STATE_DIR/edge-control.counter).
Accepted actions are a fixed list, nothing is run from the payload:
  status                 report the services that are running, plus the version, clock, certificate end, disk and whether edge-translate is on
  restart <service>     stop and start one of the pod's own services (never zenoh or edge-control itself)
Every outcome, accepted or refused, goes to <topic root>/ctl/status as JSON and to the log.

A router that joined a T2 obeys two signers, listed in POD_STATE_DIR/command-signers.json: the T2 by name with the T2's CA, and any
gateway<N> with the EFDI root. Each has its own CA and its own counter.

On a scripts/edge.py router (EDGE_PARTS_FILE is set) there are no shell scripts: status, logs, config (the CONFIGURABLE keys), restart and update are
done, and scripts/edge.py restarts or updates after the answer has gone out. Nothing else is done there.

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

import edge_release
from namespace_prefix import topic_root
from protocols.vendors.random import edge_commands
from signed_command import CommandError, verify

SLOT = topic_root()    # the full data root (prefix/partner), the key space the gateway's ACL grants this router
STATE = os.environ.get("POD_STATE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "state"))
PID_DIR = os.path.join(STATE, ".pids")
COUNTER_FILE = os.path.join(STATE, "edge-control.counter")
HELD_FILE = os.path.join(STATE, "edge-control.held")        # there: the gateway removed this router, and EnrollGate lets no sensor data out
SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts")
ROOT_PATH = os.environ.get("EDGE_CONTROL_ROOT") or os.path.join(os.environ.get("EFDI_CERT_DIR", ""), "efdi-ca-root.pem")
BASE_SIGNERS = frozenset(s.strip() for s in (os.environ.get("EDGE_CONTROL_SIGNERS") or os.environ.get("EFDI_PARENT_NAMESPACE") or "gateway1").split(",") if s.strip())
GATEWAYS_FILE = os.path.join(STATE, "gateways.json")       # the gateways an already trusted gateway told this router about (name, console URL)
_GATEWAY_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_GATEWAY_URL = re.compile(r"^https://[A-Za-z0-9.\-\[\]:]{1,253}(:[0-9]{1,5})?$")


def known_gateways(path: str | None = None) -> list[dict]:
    try:
        with open(path or GATEWAYS_FILE, encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return []
    return [g for g in value if isinstance(g, dict) and isinstance(g.get("name"), str) and _GATEWAY_NAME.match(g["name"])
            and isinstance(g.get("url"), str) and _GATEWAY_URL.match(g["url"])][:16] if isinstance(value, list) else []


# The names this router obeys: the ones it was installed with, plus every gateway a trusted gateway vouched for. Kept as ONE set object that is
# updated in place, because the command handler and the intent pull both hold it.
SIGNERS = set(BASE_SIGNERS) | {g["name"] for g in known_gateways()}


# A gateway's certificate name is its host name, gateway<N>. Only the CA can issue
# one, and a gateway's other certificates (gateway<N>-router1, gateway<N>-policy1) never match.
GATEWAY_NAME = re.compile(r"^gateway[0-9]+$")


def signers_for(envelope) -> set[str]:
    """Who this router obeys for this message: the installed names, the gateways it was told about, and ANY certificate named gateway<N>.
    The last rule is what keeps a router from being locked out when every old gateway is lost and a new one is stood up: the new one needs
    only a gateway<N> certificate from the same CA, not a name this router has seen before. The chain to the CA root, the signature, the
    target and the freshness are still checked by verify()."""
    return set(SIGNERS) | gateway_names(envelope)


def gateway_names(envelope) -> set[str]:
    """The gateway<N> names in the signer's certificate. Whether its CA may carry them is for verify()."""
    try:
        if isinstance(envelope, (bytes, bytearray)):
            envelope = json.loads(envelope)
        from cryptography import x509
        from cryptography.x509.oid import NameOID
        leaf = x509.load_pem_x509_certificates(envelope["chain"].encode())[0]
        return {str(a.value) for a in leaf.subject.get_attributes_for_oid(NameOID.COMMON_NAME) if GATEWAY_NAME.fullmatch(str(a.value).lower())}
    except Exception:  # noqa: BLE001 - an unreadable message is refused by verify() with its own reason
        return set()


TRUST_FILE = "command-signers.json"      # written by scripts/edge.py from a join file


def trusted(raw, root_pem: bytes | None) -> list[tuple]:
    """(CA root, the names it may sign for, where its replay counter is) for each signer this router obeys. () = the one counter of before."""
    path = os.path.join(STATE, TRUST_FILE)
    if not os.path.exists(path):
        return [(root_pem, signers_for(raw), ())]
    with open(path, encoding="utf-8") as handle:
        entries = json.load(handle)["signers"]
    found = []
    for entry in entries:
        with open(os.path.join(STATE, entry["ca"]), "rb") as handle:
            ca = handle.read()
        if entry.get("gateway"):
            found.append((ca, gateway_names(raw), ()))
        else:
            names = set(entry["names"])
            found.append((ca, names, ("{}.{}".format(COUNTER_FILE, "-".join(sorted(names))),)))
    return found


def apply_gateways(gateways: list, path: str | None = None) -> dict:
    """Remember every gateway of the group (from an intent a trusted gateway signed): this router then obeys each of them and may ask any of them
    for its intent, so it belongs to no single gateway. One bad entry refuses the whole list. An empty list goes back to the installed names.
    A gateway taken off the list is no longer obeyed (unless it is one of the installed names)."""
    path = path or GATEWAYS_FILE
    if not isinstance(gateways, list) or len(gateways) > 16 or not all(
            isinstance(g, dict) and isinstance(g.get("name"), str) and _GATEWAY_NAME.match(g["name"]) and isinstance(g.get("url"), str)
            and _GATEWAY_URL.match(g["url"].rstrip("/")) for g in gateways):
        return {"ok": False, "error": "not a valid list of gateways"}
    clean = [{"name": g["name"], "url": g["url"].rstrip("/")} for g in gateways]
    try:
        with open(path + ".tmp", "w", encoding="utf-8") as handle:
            json.dump(clean, handle)
        os.replace(path + ".tmp", path)
    except OSError as exc:
        return {"ok": False, "error": "{}: {}".format(type(exc).__name__, exc)}
    SIGNERS.clear()
    SIGNERS.update(BASE_SIGNERS | {g["name"] for g in clean})
    return {"ok": True, "gateways": len(clean)}
# zenoh is the link the command arrived on; edge-control is this process.
RESTARTABLE = {"cert-renewer", "presence", "supervisor", "router-watchdog", "edge-udp-ingress", "edge-translate"}

# What the gateway may change in this router's compose/.env, and nothing else: no addresses, ports, certificates, credentials or ACLs.
# key -> (kind, low, high, service to restart afterwards). A command naming any other key, or a bad value, is refused as a whole.
ENV_FILE = os.environ.get("EDGE_ENV_FILE") or os.path.join(SCRIPTS, "..", "compose", ".env")
_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
DENIED = {"EDGE_CONTROL_ROOT", "EDGE_CONTROL_SIGNERS", "EDGE_MODE"}      # changing these remotely could hand the router to someone else or lock the gateway out
CONFIGURABLE = {
    "EDGE_TRANSLATE": ("flag", 0, 1, "edge-translate"),
    "EDGE_TRANSLATE_CATEGORIES": ("categories", 1, 255, "edge-translate"),
    "EDGE_BUFFER_SAMPLES": ("int", 0, 100000, "edge-udp-ingress"),
}


def valid_setting(key: str, value) -> str | None:
    """The cleaned value for an allowed key, or None when the key is not allowed or the value is not acceptable."""
    if not isinstance(key, str) or not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    text = str(value).strip()
    if key not in CONFIGURABLE:
        # Any other setting of this router may be changed too (full control from the gateway), as one plain line: a valid name, no
        # newline, no NUL, not too long. Only the keys that decide who may command this router are refused.
        return text if _KEY_RE.fullmatch(key) and key not in DENIED and len(text) <= 500 and not any(c in text for c in "\n\r\0") else None
    kind, low, high, _ = CONFIGURABLE[key]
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
        return {"ok": False, "error": "not allowed or not valid: {}".format(", ".join(sorted(str(k) for k in refused))), "refused_always": sorted(DENIED)}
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
    restart = {CONFIGURABLE[k][3] for k in clean if k in CONFIGURABLE}
    if "EDGE_TRANSLATE" in clean:
        restart.add("edge-udp-ingress")      # it gives CoT to the translator only when started with the setting
    return {"ok": True, "applied": clean, "restart": sorted(restart),
            "note": "written to .env; restart the services that read it (the listed ones are known; for other keys restart the service that uses them)"}


def _tail(text: str, limit: int = 16000) -> str:
    return text if len(text) <= limit else "…" + text[-limit:]


def run_command(args: dict) -> dict:
    """Run a command on this router for the gateway: `argv` (a list, no shell) or `shell` (one string). No terminal, a time limit (default 60 s, at
    most 900 s) and capped output; a command that fails, hangs or does not exist is an answer, never an exception."""
    argv, shell = args.get("argv"), args.get("shell")
    if (argv is None) == (shell is None):
        return {"ok": False, "error": "exec needs either argv (a list of strings) or shell (a string)"}
    if argv is not None and not (isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv)):
        return {"ok": False, "error": "argv must be a non-empty list of strings"}
    if shell is not None and not isinstance(shell, str):
        return {"ok": False, "error": "shell must be a string"}
    try:
        timeout = min(900, max(1, int(args.get("timeout_s", 60))))
    except (TypeError, ValueError):
        return {"ok": False, "error": "timeout_s must be a number"}
    try:
        result = subprocess.run(argv if argv is not None else ["bash", "-c", shell], capture_output=True, text=True, timeout=timeout,
                                stdin=subprocess.DEVNULL, cwd=os.path.join(SCRIPTS, ".."), env={**os.environ, "EFDI_NONINTERACTIVE": "1"})
    except subprocess.TimeoutExpired as exc:
        return {"ok": False, "error": "timed out after {} s".format(timeout), "stdout": _tail((exc.stdout or b"").decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""))}
    except OSError as exc:
        return {"ok": False, "error": "{}: {}".format(type(exc).__name__, exc)}
    return {"ok": result.returncode == 0, "rc": result.returncode, "stdout": _tail(result.stdout), "stderr": _tail(result.stderr)}


def in_container() -> bool:
    return os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv")


def _detached(shell: str) -> None:
    subprocess.Popen(["sh", "-c", shell], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def reboot() -> dict:
    """Reboot the DEVICE after the answer has gone out (a few seconds later, detached), so the gateway is told before the link drops.
    Inside a container this is not possible from here: the host's reboot has to be configured (EFDI_HOST_REBOOT_CMD in compose/.env, for
    example an ssh command to the RutOS host) and the answer says so when it is not. `restart_pod` restarts the container instead."""
    if in_container():
        command = os.environ.get("EFDI_HOST_REBOOT_CMD", "").strip()
        if not command:
            return {"ok": False, "error": "this router runs in a container and no host reboot path is configured (EFDI_HOST_REBOOT_CMD); restart_pod restarts the container"}
        shell = "sleep 5; " + command
    else:
        shell = "sleep 5; (sudo -n reboot || reboot)"
    try:
        _detached(shell)
    except OSError as exc:
        return {"ok": False, "error": "{}: {}".format(type(exc).__name__, exc)}
    return {"ok": True, "note": "rebooting the device in about 5 seconds"}


def self_destruct(args: dict) -> dict:
    """Wipe everything EFDI from this router (scripts/self-destruct.sh --execute), for a lost or compromised device. The order must carry
    `confirm` equal to "WIPE <this machine's hostname>": a wrong name is refused and the answer names the right one, so a wipe cannot land on
    a router the operator did not mean. Runs detached a few seconds later so the answer goes out first. It cannot be undone; inside a container
    it wipes the pod, not the host around it (scripts/router/self-destruct-host.sh is run on the host by hand)."""
    import socket
    expected = "WIPE " + socket.gethostname()
    if not isinstance(args, dict) or args.get("confirm") != expected:
        return {"ok": False, "error": "confirm must be exactly 'WIPE <hostname>' of this router", "hostname": socket.gethostname()}
    # On a plain host self-destruct.sh also removes the NetBird identity. In a container NetBird lives on the device around it, out of reach:
    # EFDI_HOST_WIPE_CMD (compose/.env, like EFDI_HOST_REBOOT_CMD: for example an ssh command that runs self-destruct-host.sh --execute
    # --confirm "WIPE <device hostname>" on the RutOS host) is run first; it removes the container, NetBird and the host directories. The
    # pod wipe follows in case the host command failed or left the container alive.
    host_cmd = os.environ.get("EFDI_HOST_WIPE_CMD", "").strip() if in_container() else ""
    shell = 'sleep 5; ' + ('( {} ) >/dev/null 2>&1 </dev/null; '.format(host_cmd) if host_cmd else '') + 'exec "$@" >/dev/null 2>&1 </dev/null'
    try:
        subprocess.Popen(["sh", "-c", shell, "wipe", os.path.join(SCRIPTS, "self-destruct.sh"), "--execute",
                          "--confirm", expected], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        return {"ok": False, "error": "{}: {}".format(type(exc).__name__, exc)}
    host = "host" if not in_container() else ("host command configured" if host_cmd else "pod only")
    note = "wiping this router in about 5 seconds; remove its certificate name and its NetBird peer on the server side now"
    if host == "pod only":
        note += ". This router runs in a container and EFDI_HOST_WIPE_CMD is not set: the NetBird identity and the host files of the device are NOT wiped"
    return {"ok": True, "started": True, "scope": host, "netbird_wiped": host != "pod only", "note": note}


def restart_pod() -> dict:
    """Restart the CONTAINER this router runs in: stop its first process, which stops the router cleanly (the entrypoint traps TERM) and exits;
    Docker's restart policy then starts the container again and the entrypoint brings the router back. Not possible outside a container."""
    if not in_container():
        return {"ok": False, "error": "this router does not run in a container; use reboot for the device or restart for one service"}
    try:
        _detached("sleep 5; (sudo -n kill -TERM 1 || kill -TERM 1)")
    except OSError as exc:
        return {"ok": False, "error": "{}: {}".format(type(exc).__name__, exc)}
    return {"ok": True, "note": "restarting the container in about 5 seconds (it must have a restart policy, or it stays down)"}


def service_log(args: dict) -> dict:
    """The last lines of one service's log (at most 500)."""
    service = args.get("service")
    if not isinstance(service, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", service):
        return {"ok": False, "error": "service must be a service name"}
    try:
        lines = min(500, max(1, int(args.get("lines", 100))))
    except (TypeError, ValueError):
        return {"ok": False, "error": "lines must be a number"}
    path = os.path.join(STATE, "logs", service + ".log")
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = "".join(handle.readlines()[-lines:])
    except OSError as exc:
        return {"ok": False, "error": "no log for {}: {}".format(service, exc)}
    return {"ok": True, "service": service, "log": _tail(text)}


UPDATE_LOG = os.path.join(STATE, "logs", "update.log")          # `logs` with service "update" reads it
LEDGER = os.path.join(STATE, "deploy-history.jsonl")           # append-only: one row when an update starts (pending), one when it ends (done / failed)
INTENT_STATE = os.path.join(STATE, "intent-applied.json")        # what fleet intent this router has applied (intent_pull.py)
OS_RESULT = os.path.join(STATE, "last-os-update.json")        # same shape, for os_update
UPDATE_RESULT = os.path.join(STATE, "last-update.json")         # {"state": "running"} while it runs, then {"state": "done", "rc": n, ...}


def git_version() -> str | None:
    try:
        return subprocess.run(["git", "describe", "--tags", "--always"], cwd=os.path.join(SCRIPTS, ".."), capture_output=True, text=True, timeout=10,
                              stdin=subprocess.DEVNULL).stdout.strip() or None
    except (subprocess.TimeoutExpired, OSError):
        return None


def ledger_row(path: str, row: dict) -> None:
    """Append one JSON line to the deploy ledger (what was deployed, from what, when, with what outcome). Never raises: a full disk must not stop an update."""
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"ts": int(time.time()), "operator": "gateway", **row}, sort_keys=True) + "\n")
    except OSError:
        pass


def ledger_tail(path: str, count: int = 3) -> list[dict]:
    try:
        with open(path, encoding="utf-8") as handle:
            rows = [json.loads(line) for line in handle.read().splitlines()[-count:] if line.strip()]
        return [r for r in rows if isinstance(r, dict)]
    except (OSError, ValueError):
        return []


def update(args: dict) -> dict:
    """Move this router to a release tag, or back to the previous version, with its own update.sh (no questions, up to 15 minutes).
    The update stops every service, including this one, so it must not be a child that dies with us: it is started detached, its output goes to
    a log file (no pipe to lose), and the answer is only "started". The outcome is in `status` (last_update, version) and in `logs` (service update)."""
    if args.get("rollback"):
        flags, label = ["--rollback"], "rollback"
    else:
        tag = args.get("to")
        if not isinstance(tag, str) or not re.fullmatch(r"[A-Za-z0-9._/-]{1,64}", tag) or tag.startswith("-"):
            return {"ok": False, "error": "update needs 'to': a release tag, or rollback: true"}
        flags, label = ["--to", tag], tag
    try:
        os.makedirs(os.path.dirname(UPDATE_LOG), exist_ok=True)
        with open(UPDATE_RESULT, "w", encoding="utf-8") as handle:
            json.dump({"state": "running", "to": label, "at": int(time.time())}, handle)
        ledger_row(LEDGER, {"action": "update", "ref": label, "prior_ref": git_version(), "state": "pending"})
        script = ('"$@" >"$EFDI_UPD_LOG" 2>&1 </dev/null; rc=$?; '
                  'printf \'{"state": "done", "to": "%s", "rc": %s, "at": %s}\\n\' "$EFDI_UPD_TO" "$rc" "$(date +%s)" >"$EFDI_UPD_RESULT"; '
                  'if [ "$rc" = 0 ]; then st=done; else st=failed; fi; '
                  'printf \'{"action": "update", "operator": "gateway", "rc": %s, "ref": "%s", "state": "%s", "ts": %s}\\n\' "$rc" "$EFDI_UPD_TO" "$st" "$(date +%s)" >>"$EFDI_UPD_LEDGER"')
        subprocess.Popen(["sh", "-c", script, "update", os.path.join(SCRIPTS, "update.sh"), *flags, "--yes"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                         env={**os.environ, "EFDI_NONINTERACTIVE": "1", "GIT_TERMINAL_PROMPT": "0", "EFDI_UPD_LOG": UPDATE_LOG,
                              "EFDI_UPD_RESULT": UPDATE_RESULT, "EFDI_UPD_TO": label, "EFDI_UPD_LEDGER": LEDGER})
    except OSError as exc:
        return {"ok": False, "error": "{}: {}".format(type(exc).__name__, exc)[-300:]}
    return {"ok": True, "started": True, "note": "update runs detached; see status (last_update, version) and logs (service update)"}


def read_counter(path: str | None = None) -> int:
    try:
        return int(open(path or COUNTER_FILE).read().strip())
    except (OSError, ValueError):
        return 0


def set_held(held: bool) -> bool:
    """Stop the sensor data of this router, or let it go again. True when data could leave before."""
    was_open = read_counter() > 0 and not os.path.exists(HELD_FILE)
    if held:
        os.makedirs(STATE, exist_ok=True)
        open(HELD_FILE, "w").close()
    elif os.path.exists(HELD_FILE):
        os.remove(HELD_FILE)
    return was_open


def write_counter(value: int, path: str | None = None) -> None:
    path = path or COUNTER_FILE
    os.makedirs(STATE, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        fh.write(str(value))
    os.replace(tmp, path)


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


_BUILT: int | None = None
STATS_DIR = os.environ.get("EFDI_STATS_DIR") or os.path.join(STATE, "stats")


def local_traffic(directory: str | None = None) -> dict:
    """This router's own counters per feed (the data_stats snapshots written by the ingest bridges): what it received from its sensors and what it published
    towards the gateway, whether or not the link was up. The gateway compares them with what reached it. Integers only, at most 40 feeds."""
    directory = directory or STATS_DIR
    out: dict = {}
    try:
        names = sorted(n for n in os.listdir(directory) if n.endswith(".json"))[:40]
    except OSError:
        return out
    for name in names:
        try:
            with open(os.path.join(directory, name), encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            out[name[:-5]] = {k: int(data[k]) for k in ("frames_in", "bytes_in", "frames_out", "bytes_out") if isinstance(data.get(k), (int, float)) and not isinstance(data.get(k), bool)}
            if isinstance(data.get("since"), (int, float)) and not isinstance(data.get("since"), bool):
                out[name[:-5]]["since"] = int(data["since"])
    return out


def os_update(args: dict) -> dict:
    """Patch the host OS (update.sh --os-only: apt update + upgrade; the code is not touched) and answer at once. Detached like `update`, because
    apt may restart services; the outcome is in `status` (last_os_update, os). A reboot is NOT done here: the fleet command `reboot` is separate."""
    try:
        os.makedirs(os.path.dirname(UPDATE_LOG), exist_ok=True)
        with open(OS_RESULT, "w", encoding="utf-8") as handle:
            json.dump({"state": "running", "at": int(time.time())}, handle)
        ledger_row(LEDGER, {"action": "os_update", "state": "pending"})
        script = ('"$@" >"$EFDI_UPD_LOG" 2>&1 </dev/null; rc=$?; '
                  'printf \'{"state": "done", "rc": %s, "at": %s}\\n\' "$rc" "$(date +%s)" >"$EFDI_OS_RESULT"; '
                  'if [ "$rc" = 0 ]; then st=done; else st=failed; fi; '
                  'printf \'{"action": "os_update", "operator": "gateway", "rc": %s, "state": "%s", "ts": %s}\\n\' "$rc" "$st" "$(date +%s)" >>"$EFDI_UPD_LEDGER"')
        subprocess.Popen(["sh", "-c", script, "os_update", os.path.join(SCRIPTS, "update.sh"), "--os-only", "--yes"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                         env={**os.environ, "EFDI_NONINTERACTIVE": "1", "EFDI_UPD_LOG": UPDATE_LOG, "EFDI_OS_RESULT": OS_RESULT, "EFDI_UPD_LEDGER": LEDGER})
    except OSError as exc:
        return {"ok": False, "error": "{}: {}".format(type(exc).__name__, exc)[-300:]}
    return {"ok": True, "started": True, "note": "OS patching runs detached; see status (last_os_update, os) and logs (service update)"}


def os_facts() -> dict | None:
    """pending=<packages to upgrade> reboot=<0|1> from scripts/_os.sh; None when it cannot be read (not an apt host)."""
    try:
        line = subprocess.run(["bash", "-c", '. "$1/_os.sh"; os_state', "x", SCRIPTS], capture_output=True, text=True, timeout=20,
                              stdin=subprocess.DEVNULL).stdout.strip()
        found = dict(part.split("=", 1) for part in line.split() if "=" in part)
        return {"pending": int(found["pending"]), "reboot_required": found.get("reboot") == "1"}
    except (subprocess.TimeoutExpired, OSError, KeyError, ValueError):
        return None


def facts() -> dict:
    """What the gateway needs to know about this router besides which services run; any item that cannot be read is None."""
    out: dict = {"now": int(time.time()), "edge_translate": os.environ.get("EDGE_TRANSLATE") == "1"}
    try:
        out["version"] = subprocess.run(["git", "describe", "--tags", "--always"], cwd=os.path.join(SCRIPTS, ".."), capture_output=True,
                                        text=True, timeout=10, stdin=subprocess.DEVNULL).stdout.strip() or None
    except (subprocess.TimeoutExpired, OSError):
        out["version"] = None
    out["deploy_history"] = ledger_tail(LEDGER)
    import clock_guard      # a clock behind the time it remembered (or the build time of this checkout) means a cold boot without a clock
    global _BUILT
    if _BUILT is None:
        _BUILT = clock_guard.build_time() or 0
    out["clock"] = {k: v for k, v in clock_guard.check(built=_BUILT).items() if k in ("ok", "last_known", "behind_s")}
    out["traffic"] = local_traffic()
    import intent_pull
    applied = intent_pull.read_state(INTENT_STATE)
    out["intent"] = {"version": applied.get("version"), "error": applied.get("error"), "at": applied.get("at")} if applied else None
    try:
        with open("/proc/uptime", encoding="utf-8") as handle:      # lets the gateway see that a reboot really happened
            out["uptime_s"] = int(float(handle.read().split()[0]))
    except (OSError, ValueError, IndexError):
        out["uptime_s"] = None
    try:
        with open("/proc/1/stat", encoding="utf-8") as handle:      # how long this container (or host) has been running: a container restart resets it
            started = int(handle.read().rsplit(")", 1)[1].split()[19]) / os.sysconf("SC_CLK_TCK")
        out["pod_uptime_s"] = int((out["uptime_s"] or 0) - started) if out.get("uptime_s") is not None else None
    except (OSError, ValueError, IndexError):
        out["pod_uptime_s"] = None
    try:
        with open(UPDATE_RESULT, encoding="utf-8") as handle:
            out["last_update"] = json.load(handle)
    except (OSError, ValueError):
        out["last_update"] = None
    try:
        with open(OS_RESULT, encoding="utf-8") as handle:
            out["last_os_update"] = json.load(handle)
    except (OSError, ValueError):
        out["last_os_update"] = None
    out["os"] = None if PARTS else os_facts()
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


PARTS = os.environ.get("EDGE_PARTS_FILE")      # set by scripts/edge.py: this router is one Python supervisor and its parts
_AFTER: list = []      # what waits until the answer has been published: it stops the router the answer travels through


def _request(job: dict) -> None:
    """For the supervisor in scripts/edge.py; it gives the answer a moment to leave first."""
    _AFTER.append(lambda: edge_release.put_file(os.path.join(STATE, "request.json"), json.dumps(job)))


def execute_here(action: str, args: dict) -> dict:
    """The commands of a scripts/edge.py router. It has no shell, so what is not named here is not done; `config` takes only the CONFIGURABLE keys,
    because another key could point the router at other certificates or load other code."""
    import presence      # here, not at the top: it loads zenoh
    part_of = {service: part for part, service in presence.PART_SERVICES.items()}
    if action == "status":
        return {"ok": True, "running": sorted(presence.parts_running(PARTS)), "config": read_env(), **facts()}
    if action == "restart":
        service = args.get("service")
        part = part_of.get(service)
        if part in (None, "commands"):
            return {"ok": False, "error": "service not restartable: {!r}".format(service)}
        _request({"restart": part})
        return {"ok": True, "service": service, "note": "restarting after this answer"}
    if action == "config":
        settings = args.get("set") if isinstance(args.get("set"), dict) else {}
        other = sorted(str(key) for key in settings if key not in CONFIGURABLE)
        if other:
            return {"ok": False, "error": "this router does not let a command change: {}".format(", ".join(other))}
        return apply_settings(args.get("set"))
    if action == "logs":
        service = args.get("service")
        return service_log({**args, "service": part_of.get(service, service)})
    if action == "update":
        try:
            commit, label = edge_release.target(args.get("to"), bool(args.get("rollback")), STATE)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        edge_release.put_file(UPDATE_RESULT, json.dumps({"state": "running", "to": label, "at": int(time.time())}))
        _request({"update": commit, "to": label, "back": bool(args.get("rollback"))})
        return {"ok": True, "started": True, "note": "update runs after this answer; see status (last_update, version) and logs (service update)"}
    return {"ok": False, "error": "this router does not do {!r} (status, logs, config, restart, update)".format(action)}


def execute(payload: dict) -> dict:
    action, args = payload["action"], payload.get("args") or {}
    if isinstance(action, str) and action in edge_commands.ACTIONS:      # the shape first; each action below still applies this router's own rules
        try:
            edge_commands.validate(action, args)
        except ValueError as exc:
            out = {"ok": False, "error": str(exc)}
            if action == "self_destruct":                               # the answer names this router, so the order can be typed again
                import socket
                out["hostname"] = socket.gethostname()
            return out
    if PARTS:
        return execute_here(action, args if isinstance(args, dict) else {})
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
    if action == "exec":
        return run_command(args if isinstance(args, dict) else {})
    if action == "reboot":
        return reboot()
    if action == "restart_pod":
        return restart_pod()
    if action == "logs":
        return service_log(args if isinstance(args, dict) else {})
    if action == "update":
        return update(args if isinstance(args, dict) else {})
    if action == "os_update":
        return os_update(args if isinstance(args, dict) else {})
    if action == "self_destruct":
        return self_destruct(args if isinstance(args, dict) else {})
    return {"ok": False, "error": "unknown action: {!r}".format(action)}


def handle(raw: bytes, root_pem: bytes, now: float | None = None) -> dict:
    """Verify and execute one command; returns the status record to publish."""
    try:
        signers = trusted(raw, root_pem)
    except (OSError, ValueError, KeyError, TypeError):
        return {"ok": False, "refused": "this router's list of command signers cannot be read"}
    refusals = []
    for root, names, counter in signers:
        try:
            payload = verify(raw, root_pem=root, signers=names, target=SLOT, last_counter=read_counter(*counter), now=now)
            break
        except CommandError as exc:
            refusals.append(str(exc))
    else:
        # The signer whose CA fits knows the reason; "another CA" is what every other entry says.
        return {"ok": False, "refused": next((r for r in refusals if "chain to" not in r), (refusals or ["no signer is trusted"])[0])}
    hold, by_gateway = payload["action"] == "hold", not counter
    try:
        # A gateway commands the routers on its list, so each of its commands lets the data go, except "hold", which it sends to a router it removed.
        # Before the counter: the counter alone would open the gate.
        was_open = set_held(hold) if by_gateway else None
        write_counter(payload["counter"], *counter)    # before running, so a crash mid-command cannot replay it
        if not hold:
            record = execute(payload)
        elif by_gateway:
            record = {"ok": True, "was_open": was_open, "note": "sends no sensor data until a gateway's next command"}
        else:
            record = {"ok": False, "error": "only the gateway holds a router; to cut it off, remove it at the T2"}
    except Exception as exc:  # noqa: BLE001 — the gateway must always get an answer
        record = {"ok": False, "error": "{}: {}".format(type(exc).__name__, exc)[:300]}
    record.update(action=payload["action"], counter=payload["counter"])
    return record


def _update_state() -> dict:
    try:
        with open(UPDATE_RESULT, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


SIGNERS_FILE = os.path.join(STATE, "allowed_signers")           # read by update.sh for `--to <tag>` (git verify-tag); written from the gateway's intent
_SIGNER_LINE = re.compile(r'^[A-Za-z0-9._@+-]{1,128} namespaces="git" (ssh-ed25519|sk-ssh-ed25519@openssh\.com|ecdsa-sha2-nistp(256|384|521)|ssh-rsa) [A-Za-z0-9+/=]{20,2048}( [^\n]{0,128})?$')


def apply_signers(text: str, path: str | None = None) -> dict:
    """Write the gateway's allowed-signers list as this router's own. Every line is checked first (SSH signature format, namespace git); one bad line
    refuses the whole list and leaves the old file. Atomic, world-readable (a public key list), at most 20 keys."""
    path = path or SIGNERS_FILE
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not lines or len(lines) > 20 or not all(_SIGNER_LINE.match(ln) for ln in lines):
        return {"ok": False, "error": "not a valid allowed-signers list"}
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except OSError as exc:
        return {"ok": False, "error": "{}: {}".format(type(exc).__name__, exc)}
    return {"ok": True, "keys": len(lines)}


MESH_STATE = os.path.join(STATE, "mesh.json")                 # the mesh the gateway declared, as mesh_config.py reads it (survives update.sh)
ZENOH_CONFIG = os.path.join(STATE, "zenoh", "config.json5")


def _router_listening(wait_s: float = 60.0) -> bool:
    import socket
    deadline = time.time() + wait_s
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", int(os.environ.get("ZENOH_LOCAL_TCP_PORT", "7448"))), timeout=2):
                return True
        except OSError:
            time.sleep(2)
    return False


def apply_mesh(mesh: dict | None, config_path: str | None = None, state_path: str | None = None, restart=None, listening=None) -> dict:
    """Make this router's config carry the edge mesh the gateway declared (peers, shared keys, upstream), leaving itself out; None removes it.
    Nothing is changed when the config already matches. A change keeps a `.bak-mesh-<time>` copy, restarts the router and puts the copy back if the
    router does not listen again within a minute. The declared mesh is kept in mesh.json so install.sh and update.sh do not undo it."""
    import importlib.util
    config_path, state_path = config_path or ZENOH_CONFIG, state_path or MESH_STATE
    spec = importlib.util.spec_from_file_location("mesh_config", os.path.join(SCRIPTS, "mesh_config.py"))
    mesh_config = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mesh_config)
    me = (os.environ.get("PARTNER_NAMESPACE") or "").rsplit("/", 1)[-1].lower()
    try:
        if mesh:
            others = [p for p in mesh["peers"] if str(p["name"]).lower() != me]
            peers = ",".join("{}={}".format(p["name"], p["endpoint"]) if p.get("endpoint") else str(p["name"]) for p in others)
            keys, upstream = ",".join(mesh["keys"]), ",".join(mesh.get("upstream") or [])
            gateways = ",".join(mesh.get("gateways") or [])
        else:
            peers = keys = upstream = gateways = ""
        parsed = mesh_config.parse(peers, keys, upstream, gateways)
        with open(config_path, encoding="utf-8") as handle:
            original = handle.read()
        patched = mesh_config.patch(original, *parsed)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        return {"ok": False, "error": "{}: {}".format(type(exc).__name__, exc)}
    if peers or upstream or gateways:
        with open(state_path + ".tmp", "w", encoding="utf-8") as handle:
            json.dump({"peers": peers, "keys": keys, "upstream": upstream, "gateways": gateways}, handle)
        os.replace(state_path + ".tmp", state_path)
    elif os.path.exists(state_path):
        os.remove(state_path)
    if patched == original:
        return {"ok": True, "changed": False}
    backup = "{}.bak-mesh-{}".format(config_path, time.strftime("%Y%m%d-%H%M%S"))
    shutil.copy2(config_path, backup)
    with open(config_path, "w", encoding="utf-8") as handle:
        handle.write(patched)
    if restart is None:
        import router_watchdog
        restart = router_watchdog.restart_router
    restart()
    if not (listening or _router_listening)():
        shutil.copy2(backup, config_path)
        restart()
        return {"ok": False, "error": "the router did not come back with the mesh; the previous config was put back"}
    return {"ok": True, "changed": True, "peers": len(others) if mesh else 0}


def _restart_service(service: str) -> None:
    if service in RESTARTABLE:
        run_script("stop.sh", service)
        run_script("start.sh", "--restore")


def start_intent_pull(root_pem: bytes) -> None:
    """Pull signed fleet intent from the gateway in the background, unless switched off (EDGE_INTENT_PULL=0) or the gateway address is not known."""
    import threading
    import intent_pull
    env = {k: os.environ.get(k, "") for k in ("PARTNER_NAMESPACE", "EFDI_CERT_DIR", "GATEWAY_WEBUI_URL")}
    if os.environ.get("EDGE_INTENT_PULL", "1") == "0" or not env["GATEWAY_WEBUI_URL"] or not env["EFDI_CERT_DIR"]:
        print("edge-control: intent pull is off (EDGE_INTENT_PULL=0 or GATEWAY_WEBUI_URL / EFDI_CERT_DIR not set)", flush=True)
        return
    hooks = {"hold": lambda: set_held(True), "apply_settings": apply_settings, "apply_mesh": apply_mesh, "apply_signers": apply_signers, "apply_gateways": apply_gateways,
             "gateway_urls": lambda: [g["url"] for g in known_gateways()], "signers_for": signers_for, "restart": _restart_service, "update": update, "version": git_version,
             "update_busy": lambda: _update_state().get("state") == "running", "last_update": _update_state}
    threading.Thread(target=intent_pull.loop, args=(env, root_pem, INTENT_STATE, hooks, SIGNERS), name="intent-pull", daemon=True).start()
    print("edge-control: pulling fleet intent from {}".format(env["GATEWAY_WEBUI_URL"]), flush=True)


def main() -> None:
    from protocols.gateway import open_session, payload_bytes, subscribe
    if not SLOT:
        print("edge-control: PARTNER_NAMESPACE unset — nothing to listen on, exiting", flush=True)
        return
    root_pem = None
    if not os.path.exists(os.path.join(STATE, TRUST_FILE)):
        if PARTS and os.environ.get("EDGE_MODE") != "gateway":      # the CA of a T2 must not be taken as the one that names gateways
            print("edge-control: no list of command signers (join with a join file of the T2), exiting", flush=True)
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
        while _AFTER:
            _AFTER.pop(0)()

    subscribe(session, "{}/ctl/cmd".format(SLOT), on_command)
    if PARTS:
        edge_release.put_file(os.path.join(STATE, "commands.ready"), "")      # scripts/edge.py counts an update as good only from here on
    else:
        start_intent_pull(root_pem)
    import threading
    import clock_guard
    threading.Thread(target=clock_guard.loop, name="clock-guard", daemon=True).start()
    print("edge-control: obeying signed commands on {}/ctl/cmd".format(SLOT), flush=True)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
