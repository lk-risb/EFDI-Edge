#!/usr/bin/env python3
"""An edge router on Windows (`python` in the commands below), macOS or any Linux: no Docker, no shell. Python 3.11 or newer and git.

  python3 scripts/edge.py install      the packages, then the questions, then what to do for the start with the machine
  python3 scripts/edge.py install --join <file>     the same with the join file of a T2: it asks only for the data ports
  python3 scripts/edge.py configure    only the questions again (ports, name, where the data goes)
  <Python of compose/venv> scripts/edge.py run      run it here; Ctrl-C stops it (install prints the whole command)
  <Python of compose/venv> scripts/edge.py update --to <tag>     moves the router that runs to a signed release; back when it does not start
  python3 scripts/edge.py routes       what the translator reads with the settings in the environment (for scripts/start.sh)

It takes data from sensors on the network (UDP) and from programs on this machine, translates it, and keeps it on a Zenoh router that only this machine
reaches. With the address of another Zenoh router and a certificate it sends everything on. A gateway can then send it signed commands:
status, logs, config, restart and update (compose/control/edge_control.py). On Debian, scripts/install.sh does the same and more.
Answers without questions: EFDI_INSTALL_UNATTENDED=1 and variables with the names of the settings (compose/.env.example).
"""
import base64
import getpass
import hashlib
import importlib.util
import json
import os
import plistlib
import re
import runpy
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMPOSE, PROGRAM = ROOT / "compose", ROOT / "transformer"
SETTINGS = Path(os.environ.get("EDGE_ENV_FILE") or COMPOSE / ".env")
PYTHON = "python" if sys.platform == "win32" else "python3"      # what a person types
VENV = COMPOSE / "venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
UNATTENDED = os.environ.get("EFDI_INSTALL_UNATTENDED") == "1"
RESTART_S, RENEW_CHECK_S = 3, 900
TRUST_FILE = "command-signers.json"
GATEWAY_NAMES = "gateway[0-9]+"      # when a T2 gives its gateway later: it gives the root only (hands_down in EFDI-Inter)
REPLY_S, SETTLE_S, EXIT_UPDATE = 2, 8, 75
sys.path.insert(0, str(COMPOSE / "control"))
import edge_release  # noqa: E402 - loaded once: the process that decides about an update keeps the code from before it
import log_size  # noqa: E402


def stop(reason: str) -> None:
    print(reason, file=sys.stderr)
    raise SystemExit(2)


def settings() -> dict[str, str]:
    """KEY=VALUE lines. A value is data: nothing in it is run or replaced. One pair of quotes around it is removed."""
    found = {}
    for line in SETTINGS.read_text(encoding="utf-8-sig").splitlines() if SETTINGS.is_file() else ():
        key, equals, value = line.partition("=")
        if equals and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            quoted = re.fullmatch(r"([\"'])(.*)\1", value)
            found[key] = quoted[2] if quoted else value
    return found


# ── install ──────────────────────────────────────────────────────────────────

def packages() -> None:
    def do(*command):
        if subprocess.run([str(part) for part in command], cwd=ROOT).returncode:
            stop(f"This failed, the reason is above: {' '.join(str(part) for part in command[:5])}")
    if not (PROGRAM / "main.py").is_file():
        do("git", "submodule", "update", "--init")
    # An environment without pip is one that broke off half-way.
    if not VENV.is_file() or subprocess.run([VENV, "-m", "pip", "--version"], capture_output=True).returncode:
        try:
            import ensurepip  # noqa: F401 - Debian has it in a package of its own
        except ImportError:
            stop("Python cannot make its environment here. On Debian and Ubuntu: sudo apt install python3-venv. Then run this again.")
        do(sys.executable, "-m", "venv", "--clear", COMPOSE / "venv")
    do(VENV, "-m", "pip", "install", "-q", "--require-hashes", "-r", COMPOSE / "requirements.lock")
    do(VENV, "-m", "pip", "install", "-q", "-r", PROGRAM / "requirements.txt", "-r", COMPOSE / "requirements-translate.txt")
    vendor, output = PROGRAM / "protocols" / "vendors" / "sapient", COMPOSE / "generated"
    output.mkdir(exist_ok=True)
    own = [f.relative_to(top).as_posix() for top, folder in ((PROGRAM, "protocols"), (COMPOSE, "schemas"))
           for f in sorted((top / folder).rglob("*.proto")) if "sapient_msg" not in f.parts]
    do(VENV, "-m", "grpc_tools.protoc", "-I", PROGRAM, "-I", COMPOSE, "-I", vendor, f"--python_out={output}", *own,
       *(f.relative_to(vendor).as_posix() for f in sorted((vendor / "sapient_msg").rglob("*.proto"))))


def ask(name: str, question: str, default: str = "", needed: bool = True) -> str:
    if UNATTENDED:
        answer = os.environ.get(name, default).strip()
        if needed and not answer:
            stop(f"{name} is not set: {question}")
        return answer
    while True:
        answer = input(f"  {question}{f' [{default}]' if default else ''}: ").strip() or default
        if answer or not needed:
            return answer


def ask_ports(kind: str, name: str, question: str, default: str, ours: str, other: str = "", needed: bool = True) -> str:
    """scripts/data_ports.py checks every port and says why it refuses one."""
    while True:
        answer = ask(name, question, default, needed)
        if not answer or (kind == "local" and answer.lower() == "none"):
            return ""
        done = subprocess.run([sys.executable, str(ROOT / "scripts" / "data_ports.py"), kind, answer, "--ours", ours, "--other", other], stdout=subprocess.PIPE, text=True)
        if done.returncode == 0:
            return done.stdout.strip()
        if UNATTENDED:
            raise SystemExit(2)


def ask_mode(before: str) -> str:
    """The same two questions as scripts/install.sh."""
    if not UNATTENDED:
        print("  1) Stack: the data goes to a gateway, which translates it. Needs a certificate.\n"
              "  2) Standalone: a Zenoh router and the translator on this machine. Needs no gateway or certificate; can send on to another router.")
    mode = ask("EDGE_MODE", "1 or 2", "2" if before == "standalone" else before if UNATTENDED else "1")
    if mode in ("1", "stack"):
        if not UNATTENDED:
            print("  1) Directly to the gateway\n  2) Through a T2 (an intermediate router)")
        mode = {"1": "gateway", "2": "t2"}.get(parent := ask("EDGE_PARENT", "1 or 2", "2" if before == "t2" else "1"), parent)
    mode = "standalone" if mode == "2" else mode
    if mode not in ("gateway", "t2", "standalone"):
        stop("Which kind of router: answer 1 or 2 (EDGE_MODE=gateway, t2 or standalone).")
    return mode


def aartos_here(before: str) -> str:
    if UNATTENDED:
        return before
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "data_ports.py"), "find", "--ours", before], stdout=subprocess.PIPE, text=True).stdout.strip()


def heard_here() -> dict[str, str]:
    """What sends data here now (Linux), offered after a yes; without a person nothing is looked for or taken."""
    if UNATTENDED or not sys.stdin.isatty() or sys.platform != "linux" or os.environ.get("EFDI_LISTEN_S") == "0":
        return {}
    done = subprocess.run([sys.executable, str(ROOT / "scripts" / "data_ports.py"), "find", "--listen", os.environ.get("EFDI_LISTEN_S", "20"), "--settings",
                           str(SETTINGS)], stdout=subprocess.PIPE, text=True)
    found = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
    if found:
        print(done.stdout.rstrip())
    return found if found and input("  Offer these as the answers below? [y/N]: ").strip().lower() in ("y", "yes") else {}


def own_address() -> str:
    """The address of this machine on its network; nothing is sent for it."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("10.255.255.255", 9))
            return probe.getsockname()[0]
        except OSError:
            return ""


def certificate_fits(name: str, folder: Path) -> bool | None:
    """None when the three files are not all there, else whether they fit together and are valid now (the reason is printed)."""
    files = [str(folder / "efdi-ca-root.pem"), str(folder / f"{name}-cert.pem"), str(folder / f"{name}-key.pem")]
    if not all(Path(file).is_file() for file in files):
        return None
    code = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import step_ca\n"
            "try: step_ca.check(*map(Path, sys.argv[2:5]), sys.argv[5])\nexcept ValueError as exc: sys.exit(str(exc))")
    python = str(VENV) if VENV.is_file() else sys.executable
    return not subprocess.run([python, "-c", code, str(ROOT / "scripts"), *files, name]).returncode


def certificate(name: str, folder: Path, url: str) -> None:
    """The one that is there, or a new one from the CA."""
    tool = ROOT / "scripts" / "step_ca.py"
    python = str(VENV) if VENV.is_file() else sys.executable
    fits = certificate_fits(name, folder)
    if fits is not None:
        if not fits:
            stop(f"The certificate in {folder} cannot be used.")
        return
    if not url:
        stop(f"Sending on needs a certificate: put {name}-cert.pem, {name}-key.pem and efdi-ca-root.pem into {folder}, or give the address of the CA (EFDI_STEP_CA_URL).")
    fingerprint = ask("EFDI_STEP_CA_FINGERPRINT", "SHA-256 of the CA root (64 characters)")
    if subprocess.run([python, str(tool), url, fingerprint, name, str(folder)]).returncode:
        raise SystemExit(2)


# ── joining a T2 ─────────────────────────────────────────────────────────────

def der_of(pem: str) -> bytes:
    if pem.count("BEGIN CERTIFICATE") != 1:
        raise ValueError("not one certificate")
    return ssl.PEM_cert_to_DER_cert(pem.strip())


def read_join(path: Path) -> dict:
    """The join file of a T2, checked before anything is changed. Each refusal is one sentence."""
    damaged = f"{path} is damaged or not a join file: ask the T2 for a new one."
    try:
        join = json.loads(path.read_bytes().decode("utf-8-sig"))
        version = join["version"]
    except OSError as exc:
        stop(f"{path} cannot be read ({exc.strerror}).")
    except (ValueError, KeyError, TypeError):
        stop(damaged)
    if version != 1:
        stop(f"{path} has version {version!r}, which this program does not know: update this router or ask the T2 for a new file.")
    foreign = f"{path} is not for this router: "
    address = r"[^\s\"\\]+"
    try:
        name, org = join["name"], join["org"]
        t2_name = runpy.run_path(str(COMPOSE / "protocols" / "vendors" / "random" / "edge_commands.py"))["T2_NAME"]
        inter = re.fullmatch(re.escape(org) + rf"/({t2_name})/" + re.escape(name), join["root"])
        if not (inter and re.fullmatch(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*", org) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,57}-edge", name)
                and join["endpoints"] and all(re.fullmatch(rf"(tls|quic)/{address}:[0-9]{{1,5}}", e) for e in join["endpoints"])
                and re.fullmatch(rf"https://{address}", join["ca_url"]) and re.fullmatch(r"[0-9a-fA-F:]{64,95}", join["ca_fingerprint"])
                and isinstance(join["allowed_signers"], str) and isinstance(join.get("token", ""), str)):
            stop(damaged)
        # Only a plain `false` says that there is no gateway: a damaged or old file never turns the approval gate off.
        alone = join.get("gateway", True) is False
        t2 = [s for s in join["signers"] if set(s) == {"ca", "names"}]
        gateway = [s for s in join["signers"] if set(s) == {"ca", "pattern"}]
        if len(join["signers"]) != (1 if alone else 2) or len(t2) != 1 or t2[0]["names"] != [inter[1]] or (not alone and len(gateway) != 1):
            stop(foreign + "it does not name exactly its own T2" + ("." if alone else " and the gateways."))
        # <prefix>[0-9]+ only, as the T2 checks it: a freer pattern could name an edge, a T2 or the router of a T2 (`...-router1`), and those never command.
        names = None if alone else gateway[0]["pattern"]
        if names is not None and (not re.fullmatch(r"[a-z][a-z0-9-]*\[0-9\]\+", names) or re.fullmatch(r"(inter|.*-router)[0-9]*\[0-9\]\+", names)):
            stop(foreign + "the names it gives for the gateways are not acceptable.")
        mine, theirs = der_of(t2[0]["ca"]), None if alone else der_of(gateway[0]["ca"])
    except (KeyError, TypeError, ValueError, AttributeError):
        stop(damaged)
    if mine == theirs or hashlib.sha256(mine).hexdigest() != join["ca_fingerprint"].lower().replace(":", ""):
        stop(foreign + "the certificate authorities in it do not fit each other.")
    try:      # the token is a JWT: what it says about itself is enough to say early why the CA would refuse it
        part = join.get("token", "").split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        subject, expires = claims.get("sub", name), float(claims.get("exp", 1e12))
    except (IndexError, ValueError, TypeError, AttributeError):
        subject, expires = name, 1e12
    if subject != name:
        stop(foreign + "its one-time token is for another name.")
    if expires < time.time():
        stop(f"{path} is too old: its one-time token has expired, ask the T2 for a new one.")
    return {**join, "file": path, "t2_ca": t2[0]["ca"], "gateway_ca": None if alone else gateway[0]["ca"], "gateway_names": names}


def join_certificate(join: dict, folder: Path) -> None:
    """With the token a new certificate, and the token leaves the file. Without it (run again) the certificate that is there."""
    name, token = join["name"], join.get("token")
    if token:
        python = str(VENV) if VENV.is_file() else sys.executable
        done = subprocess.run([python, str(ROOT / "scripts" / "step_ca.py"), join["ca_url"], join["ca_fingerprint"], name, str(folder)],
                              env={**os.environ, "EFDI_STEP_TOKEN": token})
        if done.returncode:
            raise SystemExit(2)
        kept = {k: v for k, v in json.loads(join["file"].read_bytes().decode("utf-8-sig")).items() if k != "token"}
        edge_release.put_file(str(join["file"]), json.dumps(kept), mode=0o600)
        return
    if not certificate_fits(name, folder) or der_of((folder / "efdi-ca-root.pem").read_text()) != der_of(join["t2_ca"]):
        stop(f"{join['file']} was already used and its certificate is not here: ask the T2 for a new one.")


def keep_signers(join: dict, state: Path) -> None:
    """Who may command this router, and who may sign a release. Behind a T2 without a gateway nobody commands: the file then names nobody, and still
    marks that the certificate authority in the certificate folder is a T2's."""
    if join["allowed_signers"]:
        edge_release.put_file(str(state / "allowed_signers"), join["allowed_signers"])
    signers = []
    if join["gateway_ca"]:
        edge_release.put_file(str(state / "command-ca-gateway.pem"), join["gateway_ca"])
        signers = [{"ca": "command-ca-gateway.pem", "gateway": True, "pattern": join["gateway_names"]}]
    else:
        (state / "command-ca-gateway.pem").unlink(missing_ok=True)
    edge_release.put_file(str(state / TRUST_FILE), json.dumps({"signers": signers}))


def names_a_gateway(state: Path) -> bool:
    try:
        return any(s.get("gateway") for s in json.loads((state / TRUST_FILE).read_text())["signers"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def waits_for_a_gateway(state: Path) -> bool:
    """It joined a T2 that had no gateway. False for good once a gateway is named: a T2 names it once, and never another one. A damaged file does not count
    as none."""
    try:
        return json.loads((state / TRUST_FILE).read_text(encoding="utf-8")) == {"signers": []}
    except (OSError, ValueError):
        return False


def adopt() -> None:
    """Take the gateway that the T2 has now, as if the join file had named it. The certificate stays, and TRUST_FILE is written last: until then the next
    turn does all of it again."""
    found, state = settings(), check()
    if not waits_for_a_gateway(state):
        return
    root = Path(found["EFDI_CERT_DIR"]) / "efdi-ca-root.pem"
    above = step_ca().gateway_above(found["EFDI_STEP_CA_URL"], root)
    if not above:
        return
    gateway, signers = above
    name, prefix, t2 = found["PARTNER_NAMESPACE"], found["NAMESPACE_PREFIX"], root.read_text(encoding="utf-8")
    org, _, t2_name = prefix.rpartition("/")
    join = state / "gateway.join.json"
    edge_release.put_file(str(join), json.dumps({
        "version": 1, "name": name, "org": org, "root": f"{prefix}/{name}", "endpoints": found["ZENOH_FABRIC_ENDPOINT"].split(), "ca_url": found["EFDI_STEP_CA_URL"],
        "ca_fingerprint": hashlib.sha256(der_of(t2)).hexdigest(), "allowed_signers": signers,
        "signers": [{"ca": t2, "names": [t2_name]}, {"ca": gateway, "pattern": GATEWAY_NAMES}]}))
    configure(read_join(join))
    join.unlink()


def add_rules(router: str, rules: list[dict], subject: str, ids: list[str] | None = None) -> str:
    """Rules into the template's list, and into the policy of `subject`: in front of what it has, or instead of it (`ids`)."""
    router, added = re.subn(r"\n    rules: \[\n", lambda m: m[0] + "".join(f"      {json.dumps(r)},\n" for r in rules), router, count=1)
    router, changed = re.subn(rf'\{{ rules: (\[[^\]]*\]), subjects: \["{subject}"\] \}}',
                              lambda m: f'{{ rules: {json.dumps(ids if ids is not None else [r["id"] for r in rules] + json.loads(m[1]))}, subjects: ["{subject}"] }}', router)
    if (added, changed) != (1, 1):
        stop("examples/zenoh-router.json5.tmpl no longer has the access lists this program changes.")
    return router


def local_interest(router: str) -> str:
    """A publisher on this machine sends nothing until it has heard that someone asks, also when what is asked above is more than this router's own root.
    This router package keeps that from programs here unless a rule lets it through; for them only."""
    return add_rules(router, [{"id": "local-interest", "messages": ["declare_subscriber"], "flows": ["egress"], "permission": "allow", "key_exprs": ["**"]}], "local-tcp")


def send_only(router: str, root: str) -> str:
    """A router in a stack: only its own keys go up, and the one thing that comes down is its command key. Allow rules only: the router package
    on these systems refuses a deny rule only for a key wholly inside it."""
    own = [f"{root}/**", f"{root}/**/@adv/**"]
    rules = [{"id": "own-up", "messages": ["put", "delete", "reply", "declare_queryable", "liveliness_token"], "flows": ["egress"], "permission": "allow", "key_exprs": own},
             {"id": "asked-from-above", "messages": ["query", "liveliness_query"], "flows": ["ingress"], "permission": "allow", "key_exprs": own},
             {"id": "commands-asked", "messages": ["declare_subscriber"], "flows": ["egress"], "permission": "allow", "key_exprs": [f"{root}/ctl/cmd"]},
             {"id": "commands-down", "messages": ["put"], "flows": ["ingress"], "permission": "allow", "key_exprs": [f"{root}/ctl/cmd"]}]
    return add_rules(router, rules, "mtls-peer", [r["id"] for r in rules] + ["pod-admin-introspect", "wide-interest"])


# ── the questions ────────────────────────────────────────────────────────────

def configure(join: dict | None = None) -> None:
    old = settings()

    def had(key, default=""):
        return old.get(key) or default
    state = Path(os.environ.get("POD_STATE_DIR") or had("POD_STATE_DIR", str(COMPOSE / "state"))).resolve()
    folder = Path(os.environ.get("EFDI_CERT_DIR") or had("EFDI_CERT_DIR", str(state / "certs" / "efdi"))).resolve()
    state.mkdir(parents=True, exist_ok=True)
    if join:
        mode, name, prefix = "t2" if join["gateway_ca"] else "standalone", join["name"], join["root"].rsplit("/", 1)[0]
        join_certificate(join, folder)
    else:
        mode = ask_mode(had("EDGE_MODE", "standalone"))
        if mode == "gateway" and (state / TRUST_FILE).exists():
            stop(f"This router joined a T2 and trusts its CA: to connect it to a gateway directly, remove {state / TRUST_FILE} and {folder} first.")
        if mode == "t2" and not names_a_gateway(state):
            stop(f"Through a T2 the router needs its join file: run `{PYTHON} scripts/edge.py install --join <join file of the T2>`.")
        name = ask("PARTNER_NAMESPACE", "Name of this router (small letters, ends in -edge)", had("PARTNER_NAMESPACE"))
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,57}-edge", name):
            stop("The name must end in -edge and hold only letters, digits, . _ -")
        prefix = ask("NAMESPACE_PREFIX", "First part of the topics (for example xx/org)", had("NAMESPACE_PREFIX", "EFDI")).strip("/")
        if not re.fullmatch(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*", prefix):
            stop("The first part of the topics may hold only letters, digits, . _ - and /")
    ours = had("UDP_INGRESS_PORT") + "," + had("EDGE_LOCAL_PORTS")
    heard = heard_here()
    network = ask_ports("network", "UDP_INGRESS_PORT", "UDP port(s) the sensors on the network send to, comma-separated, 1024 or higher (none: no such sensors)",
                        heard.get("UDP_INGRESS_PORT") or had("UDP_INGRESS_PORT", "50000"), ours)
    if not UNATTENDED:
        print("  Data can also come from a program on this machine. An AARTOS that runs here is offered.")
    inside = ask_ports("local", "EDGE_LOCAL_PORTS", "Port(s) on this machine to take data from, comma-separated (none: no such program)", heard.get("EDGE_LOCAL_PORTS") or aartos_here(had("EDGE_LOCAL_PORTS")),
                       had("EDGE_LOCAL_PORTS"), network, needed=False)
    if network == "none" and not inside:
        stop("There is no port to take data from: give at least one.")
    bind = allow = ""
    if network != "none":
        bind = ask("UDP_INGRESS_BIND", "This machine's address on the sensor network", heard.get("UDP_INGRESS_BIND") or had("UDP_INGRESS_BIND", own_address()))
        allow = ask("UDP_INGRESS_ALLOW_SOURCE", "Sensor network allowed to send (for example 10.0.0.0/29)", heard.get("UDP_INGRESS_ALLOW_SOURCE") or had("UDP_INGRESS_ALLOW_SOURCE"))
    onward = " ".join(join["endpoints"]) if join else ask("ZENOH_FABRIC_ENDPOINT", {"gateway": "Zenoh address of the gateway (for example tls/gateway1.example.org:7447)", "t2": "Zenoh address of the T2 (for example tls/t2.example.org:7447)",
                 "standalone": "Another Zenoh router to send the data to (for example tls/router.example.org:7447; empty: keep it here)"}[mode], had("ZENOH_FABRIC_ENDPOINT"), needed=mode != "standalone")
    ca = join["ca_url"] if join else ""
    if onward and not join:
        if not all(re.fullmatch(r"(tls|quic)/[^\s\"\\]+:[0-9]{1,5}", one) for one in onward.split()):
            stop("Data leaves this machine only encrypted: write tls/<address>:<port>.")
        ca = os.environ.get("EFDI_STEP_CA_URL") or had("EFDI_STEP_CA_URL")
        if not UNATTENDED:
            ca = ask("EFDI_STEP_CA_URL", "Address of the certificate authority (https://...; empty: the files are in place)", ca, needed=False)
        certificate(name, folder, ca)
    port = os.environ.get("ZENOH_LOCAL_TCP_PORT") or had("ZENOH_LOCAL_TCP_PORT", "7448")
    root = f"{prefix}/{name}"
    chosen = {"EDGE_MODE": mode, "PARTNER_NAMESPACE": name, "NAMESPACE_PREFIX": prefix, "DATA_NAMESPACE_PREFIX": prefix, "POD_STATE_DIR": str(state),
              "EFDI_CERT_DIR": str(folder), "ZENOH_FABRIC_ENDPOINT": onward, "ZENOH_LOCAL_TCP_PORT": port, "ZENOH_LOCAL_ENDPOINT": f"tcp/127.0.0.1:{port}",
              "EFDI_STEP_CA_URL": ca, "UDP_INGRESS_PORT": network, "UDP_INGRESS_BIND": bind, "UDP_INGRESS_ALLOW_SOURCE": allow, "EDGE_LOCAL_PORTS": inside,
              "UDP_INGRESS_DISPATCH": had("UDP_INGRESS_DISPATCH", "asterix,cot,nvg,json"), "EDGE_INSTALLED_BY": "edge.py",
              **{key: value for key in ("UDP_INGRESS_MULTICAST_GROUP", "UDP_INGRESS_MULTICAST_INTERFACE", "EFDI_RENEW_URLS")
                 if (value := os.environ.get(key) or heard.get(key) or old.get(key))}}
    if f"{had('NAMESPACE_PREFIX')}/{had('PARTNER_NAMESPACE')}" != root or (mode != "standalone" and had("EDGE_MODE") == "standalone"):
        (state / "edge-control.counter").unlink(missing_ok=True)      # the approval of the gateway was for the name before
    cert, key, authority = ((folder / file).as_posix() for file in (f"{name}-cert.pem", f"{name}-key.pem", "efdi-ca-root.pem"))
    values = {"ZENOH_CONNECT_ENDPOINTS": json.dumps(onward.split()), "ZENOH_LOCAL_TCP_PORT": port, "DATA_TOPIC_ROOT": root, "INBOUND_NAMESPACE": root,
              "PARTNER_NAMESPACE": name, "NAMESPACE_PREFIX": prefix, "ZENOH_PLUGINS_LOADING_ENABLED": "false", "LISTEN_CERT_PEM": cert, "LISTEN_KEY_PEM": key,
              "CONNECT_CERT_PEM": cert, "CONNECT_KEY_PEM": key, "CA_ROOTS_PEM": authority, "STANDALONE_RULE": ', "no-data-from-above"'}
    router = (ROOT / "examples" / "zenoh-router.json5.tmpl").read_text(encoding="utf-8").replace('"tls/0.0.0.0:${ZENOH_LISTEN_PORT}", ', "")      # nobody dials in
    router = re.sub(r"\$\{([A-Z_]+)\}", lambda m: values.get(m[1], ""), router)
    router = local_interest(router)
    if mode != "standalone":
        router = send_only(router, root)
    (state / "zenoh").mkdir(parents=True, exist_ok=True)
    edge_release.put_file(str(state / "zenoh" / "config.json5"), router)
    kept = [f"{key}={value}" for key, value in old.items() if key not in chosen and key != "EDGE_REQUIRE_ENROLLED"]
    edge_release.put_file(str(SETTINGS), "\n".join(["# Written by scripts/edge.py; the settings are explained in .env.example", *(f"{k}={v}" for k, v in chosen.items()), *kept]) + "\n")
    if join:
        keep_signers(join, state)
    print(f"Written: {SETTINGS}\nThe data is at tcp/127.0.0.1:{port}, topics {root}/**" + (f", and goes on to {onward}" if onward else ""))
    if mode != "standalone":
        print("It sends no sensor data until the gateway approves this router (its Fleet page).")
        print("Signed commands of the gateway are done here: status, logs, config, restart, update.")
    elif join:
        print("Its T2 has no gateway: the data goes to the T2 at once, and nobody commands this router.")
    if network != "none" and sys.platform == "win32":
        print("Windows blocks the sensors until an administrator allows them:\n"
              f'  netsh advfirewall firewall add rule name="EFDI-Edge" dir=in action=allow protocol=UDP localport={network} remoteip={allow}')
    if network != "none" and sys.platform == "linux":
        print("This program sets no firewall. On a machine that is only an edge router, this closes everything but SSH and the ports of the router:\n"
              f"  sudo python3 {Path(__file__).resolve().with_name('firewall.py')} --settings {SETTINGS}")


def at_start(state: Path) -> str:
    """The file that starts the router with the machine, and the command that installs it: an administrator runs that, not this program."""
    this, user = Path(__file__).resolve(), getpass.getuser()
    if sys.platform == "win32":
        file = state / "start-with-windows.ps1"
        file.write_text(f"""$action = New-ScheduledTaskAction -Execute '{VENV}' -Argument '"{this}" run' -WorkingDirectory '{ROOT}'
$user = New-ScheduledTaskPrincipal -UserId '{user}' -LogonType S4U
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0 -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Stop-ScheduledTask -TaskName EFDI-Edge -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName EFDI-Edge -Action $action -Principal $user -Settings $settings -Trigger (New-ScheduledTaskTrigger -AtStartup) -Force
Start-ScheduledTask -TaskName EFDI-Edge
""", encoding="utf-8-sig")
        return f'Start with Windows (PowerShell as administrator):\n  powershell -ExecutionPolicy Bypass -File "{file}"'
    if sys.platform == "darwin":
        file = state / "org.efdi.edge.plist"
        file.write_bytes(plistlib.dumps({"Label": "org.efdi.edge", "UserName": user, "ProgramArguments": [str(VENV), str(this), "run"], "WorkingDirectory": str(ROOT),
                                         "RunAtLoad": True, "KeepAlive": True}))
        return f"Start with macOS:\n  sudo cp '{file}' /Library/LaunchDaemons/ && {{ sudo launchctl bootout system/org.efdi.edge 2>/dev/null; sudo launchctl bootstrap system /Library/LaunchDaemons/{file.name}; }}"
    file = state / "efdi-edge.service"
    file.write_text(f"""[Unit]
Description=EFDI edge router
After=network-online.target
Wants=network-online.target
[Service]
User={user}
WorkingDirectory={ROOT}
ExecStart="{VENV}" "{this}" run
Restart=always
RestartSec=5
[Install]
WantedBy=multi-user.target
""", encoding="utf-8")
    return f"Start with the machine:\n  sudo cp '{file}' /etc/systemd/system/ && sudo systemctl enable efdi-edge && sudo systemctl restart efdi-edge"


def routes(found) -> list[str]:
    """What the translator reads (scripts/start.sh asks this too). In a stack the gateway translates; on its own nobody else would. The samples of an AARTOS on
    this machine have no other reader anywhere."""
    alone, names = found.get("EDGE_MODE") == "standalone", []
    if (found.get("EDGE_TRANSLATE") or ("1" if alone else "0")) == "1":
        categories = [c.strip() for c in (found.get("EDGE_TRANSLATE_CATEGORIES") or ("" if alone else "34,48")).split(",") if c.strip().isdigit()]
        if not categories:
            asterix = json.loads((PROGRAM / "protocols" / "vendors" / "asterix" / "cat.route.json").read_text(encoding="utf-8"))
            categories = [route["name"].removeprefix("cat") for route in asterix["routes"]]
        names = [f"cat{c}@zenoh" for c in categories] + ["cot@zenoh"] + (["nvg@zenoh", "generic_json@zenoh"] if alone else [])
    return names + (["aartos"] if "aartos:" in found.get("EDGE_LOCAL_PORTS", "") else [])


# ── run ──────────────────────────────────────────────────────────────────────

def wait_until_parent_is_gone() -> None:
    """The input of this process closes then. Not sys.stdin: a thread inside its buffer crashes the interpreter when this process ends by itself."""
    while os.read(0, 1024):
        pass


def part(name: str, program: str, arguments: list[str]) -> None:
    """One part of the router, in a process of its own. It ends when the one that started it is gone: its input closes then, on every system."""
    def parent_gone():
        wait_until_parent_is_gone()
        os._exit(0)
    threading.Thread(target=parent_gone, daemon=True).start()
    if name == "router":
        import zenoh
        zenoh.init_log_from_env_or("info")
        router = zenoh.open(zenoh.Config.from_file(program))
        print(f"router {router.info.zid()} is up", flush=True)
        threading.Event().wait()
    sys.path[1:1] = [str(p) for p in (PROGRAM, PROGRAM / "control", COMPOSE, COMPOSE / "control", COMPOSE / "generated", COMPOSE / "generated" / "protocols")]
    sys.path[0] = str(Path(program).parent)
    sys.argv = [program, *arguments]
    runpy.run_path(program, run_name="__main__")


def check() -> Path:
    """The state folder of a router that can be started here; ends with the reason when there is none."""
    found = settings()
    # none, or one of scripts/install.sh. Up to v0.1.0 this program marked its own with EDGE_REQUIRE_ENROLLED=0.
    if found.get("EDGE_MODE") != "standalone" and found.get("EDGE_INSTALLED_BY") != "edge.py" and found.get("EDGE_REQUIRE_ENROLLED") != "0":
        stop(f"{SETTINGS} holds no router of this kind: run `{PYTHON} scripts/edge.py install` first.")
    if not importlib.util.find_spec("zenoh"):
        stop(f"This Python has no packages for the router. Run: {VENV} {Path(__file__).resolve()} run")
    return Path(found["POD_STATE_DIR"])


def wanted(found: dict[str, str], state: Path) -> dict[str, list[str]]:
    """The parts of this router and what each runs."""
    translate = routes(found)
    parts = {"router": [str(state / "zenoh" / "config.json5")], "data-ports": [str(COMPOSE / "bridges" / "edge_udp_ingress_bridge.py")]}
    if translate:
        parts["translate"] = [str(PROGRAM / "main.py"), *translate]
    mode = found.get("EDGE_MODE")
    if found.get("ZENOH_FABRIC_ENDPOINT"):
        managed = mode == "gateway" or (mode == "t2" and (state / TRUST_FILE).exists())
        if managed:
            parts["commands"] = [str(COMPOSE / "control" / "edge_control.py")]
        if managed or (mode == "standalone" and (state / TRUST_FILE).exists()):      # joined to a T2: it sees from it that this one is there
            parts["presence"] = [str(COMPOSE / "control" / "presence.py")]
    return parts


def stop_signals(stopping: threading.Event) -> None:
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, lambda *_: stopping.set())


def run() -> None:
    """Keeps `serve` running and does the updates that a command asks for. This process stays as it was before an update, so it can go back."""
    state, stopping = check(), threading.Event()
    stop_signals(stopping)

    def serve_process() -> subprocess.Popen:
        for marker in ("up", "commands.ready"):
            (state / marker).unlink(missing_ok=True)
        return subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "serve"], stdin=subprocess.PIPE)

    def end(child: subprocess.Popen) -> None:
        child.stdin.close()                                  # it stops its parts and ends
        try:
            child.wait(30)
        except subprocess.TimeoutExpired:
            child.kill()

    child = None
    while not stopping.is_set():
        if (state / "update.json").is_file():
            child = update(state, serve_process, end, stopping)
        elif child is None:
            child = serve_process()
        while not stopping.wait(1) and child.poll() is None:
            pass
        if not stopping.is_set() and child.returncode != EXIT_UPDATE:
            raise SystemExit(child.returncode)
    end(child)


def update(state: Path, serve_process, end, stopping: threading.Event) -> subprocess.Popen:
    """Move to the commit the command named (already verified there), start it, and go back when it does not start."""
    job = json.loads((state / "update.json").read_text(encoding="utf-8"))
    job.setdefault("old", edge_release.head())              # written down first: a machine that stops half way does it again at its next start
    edge_release.put_file(str(state / "update.json"), json.dumps(job))
    (state / "logs").mkdir(exist_ok=True)
    child, error = None, ""
    with open(state / "logs" / "update.log", "a", encoding="utf-8") as log:
        def note(text: str) -> None:
            log.write(text + "\n")
            log.flush()

        def move(commit: str, before: str, back: bool) -> None:
            edge_release.move(commit, back)
            subprocess.run([sys.executable, str(Path(__file__).resolve()), "refresh", before], check=True, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                           env={**os.environ, "EFDI_INSTALL_UNATTENDED": "1"})
        try:
            note(f"== from {job['old']} to {job['to']}")
            move(job["update"], job["old"], job.get("back", False))
            child = serve_process()
            last = time.monotonic() + float(os.environ.get("EDGE_UPDATE_WAIT_S") or 90)
            while time.monotonic() < last and child.poll() is None and not (state / "up").exists() and not stopping.is_set():
                time.sleep(0.5)
            if not (state / "up").exists():
                if stopping.is_set():
                    return child
                error = "the new version did not start"
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            error = str(exc)
        if error:
            note(error)
            if child:
                end(child)
            if edge_release.head() != job["old"]:
                try:
                    move(job["old"], job["update"], True)
                    error += "; back on the version before"
                except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                    error += f"; NOT back on the version before: {exc}"
                note(error)
            child = serve_process()
    code = 1 if error else 0
    if not error:
        edge_release.put_file(str(state / "previous-version"), job["old"] + "\n")
        edge_release.put_file(str(state / "deployed-commit"), edge_release.head() + "\n")      # as scripts/update.sh does
    edge_release.put_file(str(state / "last-update.json"),
                          json.dumps({"state": "done", "to": job["to"], "rc": code, "at": int(time.time()), **({"error": error[-500:]} if error else {})}))
    with open(state / "deploy-history.jsonl", "a", encoding="utf-8") as ledger:
        ledger.write(json.dumps({"action": "update", "ref": job["to"], "rc": code, "state": "failed" if code else "done", "ts": int(time.time())}) + "\n")
    (state / "update.json").unlink()
    return child


def ask_update(words: list[str]) -> None:
    """What the command `update` of a gateway does, asked for on this machine. Waits for the end."""
    state, back = check(), "--rollback" in words
    tag = words[words.index("--to") + 1] if "--to" in words[:-1] else None
    if not tag and not back:
        stop("Which release? edge.py update --to <tag>, or --rollback")
    if (state / "update.json").exists():
        stop("An update runs here already.")
    try:
        commit, label = edge_release.target(tag, back, str(state))
    except ValueError as reason:
        stop(str(reason))
    deployed, result, request = state / "deployed-commit", state / "last-update.json", state / "request.json"
    if commit == edge_release.head() and deployed.is_file() and deployed.read_text(encoding="utf-8").strip() == commit:
        print(f"Already at {label}")
        return
    edge_release.put_file(str(result), json.dumps({"state": "running", "to": label, "at": int(time.time())}))
    edge_release.put_file(str(request), json.dumps({"update": commit, "to": label, "back": back}))
    last = time.monotonic() + 30
    while request.exists():
        if time.monotonic() > last:
            request.unlink(missing_ok=True)
            result.unlink(missing_ok=True)
            stop("The router does not run here, so it was not updated. Start it first.")
        time.sleep(0.5)
    while (done := json.loads(result.read_text(encoding="utf-8")))["state"] != "done":
        time.sleep(1)
    if done["rc"]:
        stop(f"Not updated to {label}: {done.get('error')}")
    print(f"Updated to {label}")


def refresh(before: str) -> None:
    """The new version's own install, without questions: packages only when what they are made from changed, then the settings and the router's file."""
    if edge_release.changed(before, "compose/requirements.lock", "compose/requirements-translate.txt", "compose/schemas", "transformer"):
        packages()
    configure()


def serve() -> None:
    """The parts of the router: started, watched, restarted, stopped. It ends when `run` is gone or a command asks for an update."""
    state, stopping = check(), threading.Event()
    stop_signals(stopping)

    def parent_gone():
        wait_until_parent_is_gone()
        stopping.set()
    threading.Thread(target=parent_gone, daemon=True).start()
    logs = state / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (state / "request.json").unlink(missing_ok=True)
    processes: dict[str, subprocess.Popen] = {}
    found: dict[str, str] = {}
    parts: dict[str, list[str]] = {}
    environment: dict[str, str] = {}

    def load() -> None:
        found.clear()
        found.update(settings())
        parts.clear()
        parts.update(wanted(found, state))
        environment.update({**os.environ, **found, "EFDI_STATS_DIR": str(state / "stats"), "PYTHONUNBUFFERED": "1",
                            "EDGE_ENV_FILE": str(SETTINGS), "EDGE_PARTS_FILE": str(state / "parts.json")})

    def note() -> None:
        edge_release.put_file(str(state / "parts.json"), json.dumps({n: p.pid for n, p in processes.items()}))

    def start(name: str) -> None:
        with open(logs / f"{name}.log", "ab") as output:
            processes[name] = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "part", name, *parts[name]], env=environment, stdin=subprocess.PIPE,
                                               stdout=output, stderr=subprocess.STDOUT)
        note()

    def end(name: str) -> None:
        processes[name].terminate()
        try:
            processes[name].wait(10)
        except subprocess.TimeoutExpired:
            processes[name].kill()
        del processes[name]
        note()

    def asked() -> dict | None:
        try:
            job = json.loads((state / "request.json").read_text(encoding="utf-8"))
            (state / "request.json").unlink()
            return job
        except (OSError, ValueError):
            return None

    load()
    for name in parts:
        start(name)
    print(f"running: {', '.join(parts)}; logs in {logs}; Ctrl-C stops it", flush=True)
    renew_at, look_at, steady_since, code = 0.0, time.monotonic() + RESTART_S, time.monotonic(), 0
    while not stopping.wait(0.5):
        job = asked()
        if job:
            stopping.wait(REPLY_S)                           # the answer leaves before the router stops
            if "update" in job:
                edge_release.put_file(str(state / "update.json"), json.dumps(job))
                code = EXIT_UPDATE
                break
            load()
            for name in [n for n in processes if n == job.get("restart") or n not in parts]:
                end(name)
            for name in [n for n in parts if n not in processes]:
                start(name)
        if time.monotonic() >= look_at:
            look_at = time.monotonic() + RESTART_S
            log_size.trim(logs)
            for name, process in list(processes.items()):
                if process.poll() is not None:
                    print(f"{name} ended ({process.returncode}), starting it again; see {logs / (name + '.log')}", flush=True)
                    steady_since = time.monotonic()
                    start(name)
            if (found.get("EFDI_STEP_CA_URL") or found.get("EFDI_RENEW_URLS")) and found.get("ZENOH_FABRIC_ENDPOINT") and time.monotonic() >= renew_at:
                renew_at = time.monotonic() + RENEW_CHECK_S
                if renewed(found):
                    end("router")
                    start("router")                          # with the new certificate
                if adopted(state):
                    for name in list(reversed(processes)):
                        end(name)
                    load()
                    for name in parts:
                        start(name)
        if (state / "commands.ready").exists() and not (state / "up").exists() and time.monotonic() - steady_since >= SETTLE_S \
                and all(p.poll() is None for p in processes.values()):
            (state / "up").touch()                           # what `run` waits for after an update
    for name in list(reversed(processes)):
        end(name)
    raise SystemExit(code)


def step_ca():
    """scripts/step_ca.py, read only now: `install` runs before its packages are there."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import step_ca as module
    return module


def adopted(state: Path) -> bool:
    """A T2 without a gateway may have one now. In a process of its own: a refusal there ends that one, and this router goes on as it was."""
    if not waits_for_a_gateway(state):
        return False
    subprocess.run([sys.executable, str(Path(__file__).resolve()), "adopt"], env={**os.environ, "EFDI_INSTALL_UNATTENDED": "1"}, stdin=subprocess.DEVNULL)
    return names_a_gateway(state)


def renewed(found: dict[str, str]) -> bool:
    folder, name = Path(found["EFDI_CERT_DIR"]), found["PARTNER_NAMESPACE"]
    files = folder / "efdi-ca-root.pem", folder / f"{name}-cert.pem", folder / f"{name}-key.pem"
    try:
        return step_ca().renew_with(found, *files)
    except (OSError, ValueError) as exc:
        print(f"the certificate was not renewed, trying again in {RENEW_CHECK_S // 60} minutes: {exc}", flush=True)
        return False


def main() -> None:
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "part":
        part(sys.argv[2], sys.argv[3], sys.argv[4:])
    elif command in ("install", "configure"):
        join = None
        if len(sys.argv) == 4 and sys.argv[2] == "--join":
            join = read_join(Path(sys.argv[3]).resolve())      # before anything is installed
        elif sys.argv[2:]:
            sys.exit(__doc__)
        if command == "install":
            packages()
        configure(join)
        if command == "install":
            print(f"\nTry it now:\n  {VENV} {Path(__file__).resolve()} run\n{at_start(Path(settings()['POD_STATE_DIR']))}")
    elif command == "run":
        run()
    elif command == "serve":
        serve()
    elif command == "update":
        ask_update(sys.argv[2:])
    elif command == "adopt":
        try:
            adopt()
        except (OSError, ValueError) as exc:
            stop(f"The T2 was asked for its gateway, trying again in {RENEW_CHECK_S // 60} minutes: {exc}")
    elif command == "refresh":
        refresh(sys.argv[2])
    elif command == "routes":
        print(*routes(os.environ))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
