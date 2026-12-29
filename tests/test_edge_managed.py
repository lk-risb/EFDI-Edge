"""A scripts/edge.py router joins a T2 with one file and takes signed commands, over real Zenoh routers. Runs on Linux, Windows and macOS.

With docker and EFDI_E2E=1 the router above is also our router image, and the certificate comes from a real step-ca with a one-time token.
"""
import datetime
import hashlib
import ipaddress
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from test_data_doors import free_port, wait_for

zenoh = pytest.importorskip("zenoh")

ROOT = Path(__file__).resolve().parents[1]
EDGE = ROOT / "scripts" / "edge.py"
NAME, TOP = "a-edge", "xx/org/u1-inter/a-edge"
IMAGE = "efdi-zenoh-router:1.10.2-pq-crl-acl-3"
ALL_SERVICES = {"zenoh", "edge-udp-ingress", "presence", "edge-control"}


# ── certificates ─────────────────────────────────────────────────────────────

def make(name, issuer=None, days=2):
    """(certificate, key). Without an issuer: a CA. Complete enough for the strict chain check of signed commands and for TLS on 127.0.0.1."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    start = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)
    ca = issuer is None
    signer = key if ca else issuer[1]
    builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject if ca else issuer[0].subject).public_key(key.public_key())
               .serial_number(x509.random_serial_number()).not_valid_before(start).not_valid_after(start + datetime.timedelta(days=days))
               .add_extension(x509.BasicConstraints(ca, None), True)
               .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()), False)
               .add_extension(x509.KeyUsage(not ca, False, False, False, False, ca, ca, False, False), True))
    if not ca:
        builder = (builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(name), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
                   .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]), False))
    return builder.sign(signer, hashes.SHA256()), key


def pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def key_pem(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()


def files(folder, name, pair, root=None):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}-cert.pem").write_text(pem(pair[0]))
    (folder / f"{name}-key.pem").write_text(key_pem(pair[1]))
    for file in folder.glob("*-key.pem"):
        file.chmod(0o644)      # the router image runs as another user; these keys live for one test
    if root:
        (folder / "efdi-ca-root.pem").write_text(pem(root[0]))


@pytest.fixture(scope="module")
def pki():
    t2, efdi = make("t2-root"), make("efdi-root")
    return {"t2": t2, "efdi": efdi,
            "u1-inter": make("u1-inter", t2), "u1-inter-router1": make("u1-inter-router1", t2), "gateway4": make("gateway4", efdi), "gateway1": make("gateway1", efdi),
            "gateway4-of-t2": make("gateway4", t2), "u1-inter-of-efdi": make("u1-inter", efdi), "u2-inter": make("u2-inter", t2)}


def fingerprint(pair):
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem(pair[0]))).hexdigest()


def join_file(path, pki, port, **changes):
    content = {"version": 1, "name": NAME, "org": "xx/org", "root": TOP, "endpoints": [f"tls/127.0.0.1:{port}"], "ca_url": "https://127.0.0.1:9",
               "ca_fingerprint": fingerprint(pki["t2"]), "allowed_signers": "",
               "signers": [{"ca": pem(pki["t2"][0]), "names": ["u1-inter"]}, {"ca": pem(pki["efdi"][0]), "pattern": "gateway[0-9]+"}]}
    content.update(changes)
    path.write_text(json.dumps({k: v for k, v in content.items() if v is not None}))
    return path


def clean_env(**more):
    return {**{k: v for k, v in os.environ.items() if not k.startswith(("EDGE_", "EFDI_", "UDP_", "ZENOH_", "PARTNER_", "NAMESPACE_", "DATA_", "POD_"))}, **more}


def configure(state, *arguments, edge=EDGE, typed=None, **answers):
    env = clean_env(EDGE_ENV_FILE=str(state / "edge.env"), POD_STATE_DIR=str(state), **answers)
    if typed is None:
        env = {"EFDI_INSTALL_UNATTENDED": "1", "UDP_INGRESS_PORT": "none", "ZENOH_LOCAL_TCP_PORT": str(free_port(socket.SOCK_STREAM)), **env}
    done = subprocess.run([sys.executable, str(edge), "configure", *arguments], capture_output=True, text=True, env=env, timeout=60,
                          input=typed, **({} if typed is not None else {"stdin": subprocess.DEVNULL}))
    file = state / "edge.env"
    found = dict(line.split("=", 1) for line in file.read_text().splitlines() if "=" in line and not line.startswith("#")) if file.exists() else {}
    return done.returncode, done.stdout + done.stderr, found


# ── the router above ─────────────────────────────────────────────────────────

def open_client(endpoint):
    config = zenoh.Config()
    for key, value in (("mode", "client"), ("connect/endpoints", [endpoint]), ("scouting/multicast/enabled", False)):
        config.insert_json5(key, json.dumps(value))
    end = time.monotonic() + 30
    while True:
        try:
            return zenoh.open(config)
        except Exception:
            if time.monotonic() > end:
                raise
            time.sleep(0.3)


class Above:
    """The T2's (or gateway's) router, and the program there that sends commands."""

    def __init__(self, folder, ca, kind):
        files(folder, "upstream", make("upstream", ca), ca)
        self.tls, plain = free_port(socket.SOCK_STREAM), free_port(socket.SOCK_STREAM)
        where = "/certs" if kind == "image" else folder.as_posix()
        config = {"mode": "router", "listen/endpoints": [f"tls/127.0.0.1:{self.tls}", f"tcp/127.0.0.1:{plain}"], "scouting/multicast/enabled": False,
                  "transport/link/tls": {"root_ca_certificate": f"{where}/efdi-ca-root.pem", "listen_certificate": f"{where}/upstream-cert.pem",
                                         "listen_private_key": f"{where}/upstream-key.pem", "enable_mtls": True}}
        self.container = self.router = None
        if kind == "image":
            self.container = f"edge-above-{os.getpid()}-{self.tls}"
            (folder / "router.json5").write_text(json.dumps({"mode": "router", "listen": {"endpoints": config["listen/endpoints"]},
                                                              "scouting": {"multicast": {"enabled": False}}, "transport": {"link": {"tls": config["transport/link/tls"]}}}))
            folder.chmod(0o755)
            subprocess.run(["docker", "run", "-d", "--name", self.container, "--network", "host", "-v", f"{folder}:/certs:ro", IMAGE, "-c", "/certs/router.json5"],
                           check=True, capture_output=True)
        else:
            zc = zenoh.Config()
            for key, value in config.items():
                zc.insert_json5(key, json.dumps(value))
            self.router = zenoh.open(zc)
        self.session = open_client(f"tcp/127.0.0.1:{plain}")
        self.answers, self.seen, self.alive = [], [], set()
        self.session.declare_subscriber("xx/org/**", self._heard)
        self.counter = int(time.time() * 1000)

    def _heard(self, sample):
        key = str(sample.key_expr)
        self.seen.append(key)
        if key.endswith("/ctl/status"):
            self.answers.append(json.loads(sample.payload.to_bytes()))

    def tokens(self):
        return {str(r.ok.key_expr).rsplit("/", 1)[1] for r in self.session.liveliness().get(f"{TOP}/_meta/alive/*", timeout=3) if r.ok}

    def envelope(self, pki, signer, action, args=None, counter=None):
        sys.path.insert(0, str(ROOT / "compose" / "control"))
        import signed_command as sc
        if counter is None:
            self.counter += 1
            counter = self.counter
        leaf, key = pki[signer]
        payload = {"action": action, "args": args or {}, "target": TOP, "issued_at": time.time(), "counter": counter}
        return json.dumps(sc.sign(payload, key_pem(key).encode(), pem(leaf).encode())).encode()

    def raw(self, envelope, wait=5.0):
        before = len(self.answers)
        self.session.put(f"{TOP}/ctl/cmd", envelope)
        end = time.monotonic() + wait
        while time.monotonic() < end and len(self.answers) == before:
            time.sleep(0.05)
        return self.answers[before] if len(self.answers) > before else None

    def send(self, pki, signer, action="status", args=None, counter=None, wait=5.0):
        return self.raw(self.envelope(pki, signer, action, args, counter), wait)

    def ready(self, pki, signer, wait=45.0):
        """A status answer: the router, its link upward and its command part are all up."""
        end = time.monotonic() + wait
        while time.monotonic() < end:
            answer = self.send(pki, signer, wait=1.0)
            if answer and answer.get("ok"):
                return answer
        return None

    def close(self):
        self.session.close()
        if self.router:
            self.router.close()
        if self.container:
            subprocess.run(["docker", "rm", "-f", self.container], capture_output=True)


def image_there():
    return bool(os.environ.get("EFDI_E2E") and shutil.which("docker")) and subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode == 0


@pytest.fixture
def started(tmp_path):
    """Starts `edge.py run` the way a person does; everything is stopped afterwards."""
    processes, routers = [], []

    def run(state, edge=EDGE, **env):
        process = subprocess.Popen([sys.executable, str(edge), "run"], env=clean_env(EDGE_ENV_FILE=str(state / "edge.env"), **env),
                                   stdout=open(state / "run.txt", "a"), stderr=subprocess.STDOUT)
        processes.append(process)
        return process

    def above(ca, kind="python"):
        routers.append(Above(tmp_path / f"above{len(routers)}", ca, kind))
        return routers[-1]
    run.above = above
    yield run
    for process in processes:
        process.terminate()
    for process in processes:
        try:
            process.wait(20)
        except subprocess.TimeoutExpired:
            process.kill()
    for router in routers:
        router.close()


def logs(state):
    found = [state / "run.txt", *(state / "logs").glob("*.log")]
    return "\n".join(f"== {f.name}\n{f.read_text(errors='replace')[-1500:]}" for f in found if f.is_file())


def joined(tmp_path, pki, above, edge=EDGE, **join):
    state = tmp_path / "state dir"      # a space in the path, as on Windows
    certs = state / "certs" / "efdi"
    files(certs, NAME, make(NAME, pki["t2"]), pki["t2"])
    path = join_file(tmp_path / f"{NAME}.join.json", pki, above.tls, **join)
    code, text, found = configure(state, "--join", str(path), edge=edge, EDGE_LOCAL_PORTS=f"udp:{free_port()}")
    assert code == 0, text
    return state, found


# ── joining ──────────────────────────────────────────────────────────────────

def test_a_join_file_answers_everything_but_the_data_ports(tmp_path, pki):
    state = tmp_path / "state dir"
    files(state / "certs" / "efdi", NAME, make(NAME, pki["t2"]), pki["t2"])
    path = join_file(tmp_path / "a.join.json", pki, 7447, allowed_signers='who namespaces="git" ssh-ed25519 ' + "A" * 40 + "\n")
    inside = free_port()
    code, text, found = configure(state, "--join", str(path), typed=f"none\nudp:{inside}\n")      # two questions: more would end the input and fail
    assert code == 0, text
    assert (found["EDGE_MODE"], found["PARTNER_NAMESPACE"], found["NAMESPACE_PREFIX"]) == ("t2", NAME, "xx/org/u1-inter")
    assert (found["ZENOH_FABRIC_ENDPOINT"], found["EFDI_STEP_CA_URL"], found["EDGE_LOCAL_PORTS"]) == ("tls/127.0.0.1:7447", "https://127.0.0.1:9", f"udp:{inside}")
    signers = json.loads((state / "command-signers.json").read_text())["signers"]
    assert [(s.get("names"), s.get("gateway")) for s in signers] == [(None, True)]
    assert [(state / s["ca"]).read_text() for s in signers] == [pem(pki["efdi"][0])]
    assert "ssh-ed25519" in (state / "allowed_signers").read_text()
    assert "cannot manage" not in text


DAMAGED = "damaged"
FOREIGN = "not for this"


def jwt(**claims):
    import base64
    part = lambda value: base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")      # noqa: E731
    return f"{part({'alg': 'ES256'})}.{part(claims)}.c2ln"


@pytest.mark.parametrize("changes,reason", [
    ({"version": 2}, "version"),
    ({"signers": None}, DAMAGED),
    ({"root": "xx/org/a-edge"}, DAMAGED),
    ({"name": "a-router"}, DAMAGED),
    ({"endpoints": ["tcp/192.0.2.1:7447"]}, DAMAGED),
    ({"ca_fingerprint": "0" * 64}, FOREIGN),
    ({"token": jwt(sub="b-edge", exp=4_000_000_000)}, FOREIGN),
    ({"token": jwt(sub=NAME, exp=1_000_000_000)}, "too old"),
    ({"root": "xx/org/u1-inter-router1/a-edge"}, DAMAGED),
    ({"root": "xx/org/U1-inter/a-edge"}, DAMAGED),
    ({"root": "xx/org/u2-inter/a-edge"}, FOREIGN),
    ({"signers": "PATTERN"}, FOREIGN),
    ({"signers": "NAMES"}, FOREIGN),
    ({"signers": "SAME-CA"}, FOREIGN)])
def test_a_damaged_old_or_foreign_join_file_is_refused_in_one_sentence(tmp_path, pki, changes, reason):
    t2, efdi = pem(pki["t2"][0]), pem(pki["efdi"][0])
    wrong = {"PATTERN": [{"ca": t2, "names": ["u1-inter"]}, {"ca": efdi, "pattern": ".*"}],
             "NAMES": [{"ca": t2, "names": ["u1-inter", "gateway4"]}, {"ca": efdi, "pattern": "gateway[0-9]+"}],
             "SAME-CA": [{"ca": t2, "names": ["u1-inter"]}, {"ca": t2, "pattern": "gateway[0-9]+"}]}
    if isinstance(changes.get("signers"), str):
        changes = {"signers": wrong[changes["signers"]]}
    state = tmp_path / "state"
    files(state / "certs" / "efdi", NAME, make(NAME, pki["t2"]), pki["t2"])
    code, text, found = configure(state, "--join", str(join_file(tmp_path / "a.join.json", pki, 7447, **changes)), EDGE_LOCAL_PORTS="udp:50020")
    assert code == 2 and reason in text and len(text.strip().splitlines()) == 1 and "Traceback" not in text, text
    assert not found and not (state / "command-signers.json").exists()


@pytest.mark.parametrize("content", [b"", b"{", b"[1]", b"\xff\xfe\x00"])
def test_a_file_that_is_no_join_file_is_refused(tmp_path, content):
    path = tmp_path / "x.join.json"
    path.write_bytes(content)
    code, text, found = configure(tmp_path / "state", "--join", str(path))
    assert code == 2 and DAMAGED in text and len(text.strip().splitlines()) == 1 and not found, text


def test_a_used_join_file_without_its_certificate_is_refused(tmp_path, pki):
    code, text, found = configure(tmp_path / "state", "--join", str(join_file(tmp_path / "a.join.json", pki, 7447)), EDGE_LOCAL_PORTS="udp:50020")
    assert code == 2 and "already used" in text and not found, text


def test_a_joined_router_is_not_turned_into_a_direct_one_that_trusts_the_t2_ca_for_gateways(tmp_path, pki):
    state = tmp_path / "state"
    files(state / "certs" / "efdi", NAME, make(NAME, pki["t2"]), pki["t2"])
    assert configure(state, "--join", str(join_file(tmp_path / "a.join.json", pki, 7447)), EDGE_LOCAL_PORTS="udp:50020")[0] == 0
    code, text, found = configure(state, EDGE_MODE="gateway", EDGE_LOCAL_PORTS="udp:50020")
    assert code == 2 and "T2" in text and found["EDGE_MODE"] == "t2", text


# ── commands ─────────────────────────────────────────────────────────────────

@pytest.fixture(params=["python", "image"])
def t2_router(request, tmp_path, pki, started):
    if request.param == "image" and not image_there():
        pytest.skip("needs docker, the router image and EFDI_E2E=1")
    above = started.above(pki["t2"], request.param)
    state, _ = joined(tmp_path, pki, above)
    started(state)
    assert wait_for(lambda: above.send(pki, "u1-inter", wait=2), 45), logs(state)      # refused, so it opens nothing
    return above, state


def test_a_gateway_is_answered_and_the_router_says_what_is_alive(t2_router, pki):
    above, state = t2_router
    answer = above.send(pki, "gateway4")
    assert answer and answer["ok"] and set(answer["running"]) == ALL_SERVICES and "version" in answer, (answer, logs(state))
    assert wait_for(lambda: above.tokens() >= {"edge-control", "edge-udp-ingress", "zenoh"}, 20), above.tokens()


def test_only_a_gateway_of_efdi_commands_a_router_behind_a_t2(t2_router, pki):
    above, _ = t2_router
    for signer in ("u1-inter", "u1-inter-router1", "gateway4-of-t2", "u1-inter-of-efdi", "u2-inter"):
        answer = above.send(pki, signer)
        assert answer and "refused" in answer, (signer, answer)


def test_a_replay_is_refused(t2_router, pki):
    above, _ = t2_router
    command = above.envelope(pki, "gateway4", "status")
    assert above.raw(command)["ok"] and "already used" in above.raw(command)["refused"]


def test_only_the_commands_of_this_router_are_done(t2_router, pki):
    above, state = t2_router
    for action, args in (("exec", {"argv": ["whoami"]}), ("os_update", {}), ("restart_pod", {}), ("self_destruct", {"confirm": "WIPE " + socket.gethostname()})):
        answer = above.send(pki, "gateway4", action, args)
        assert answer and answer["ok"] is False and "does not" in answer["error"], (action, answer)
    before = (state / "edge.env").read_text()
    for key in ("PYTHONPATH", "EFDI_CERT_DIR", "POD_STATE_DIR", "ZENOH_FABRIC_ENDPOINT", "EDGE_MODE"):
        answer = above.send(pki, "gateway4", "config", {"set": {key: "1"}})
        assert answer and answer["ok"] is False, (key, answer)
    assert (state / "edge.env").read_text() == before
    assert above.send(pki, "gateway4", "config", {"set": {"EDGE_BUFFER_SAMPLES": "7"}})["ok"]
    assert above.send(pki, "gateway4", "status")["config"]["EDGE_BUFFER_SAMPLES"] == "7"
    assert above.send(pki, "gateway4", "logs", {"service": "edge-control"})["ok"]
    assert above.send(pki, "gateway4", "logs", {"service": "zenoh"})["ok"]


def test_a_restart_is_answered_first_and_commands_work_afterwards(t2_router, pki):
    above, state = t2_router
    for service in ("zenoh", "edge-udp-ingress"):
        part = {"zenoh": "router", "edge-udp-ingress": "data-ports"}[service]
        before = json.loads((state / "parts.json").read_text())[part]
        answer = above.send(pki, "gateway4", "restart", {"service": service})
        assert answer and answer["ok"] and answer["service"] == service, (answer, logs(state))
        assert wait_for(lambda: json.loads((state / "parts.json").read_text() or "{}").get(part, before) != before, 20), logs(state)
        assert above.ready(pki, "gateway4"), logs(state)
    assert above.send(pki, "gateway4", "restart", {"service": "edge-control"})["ok"] is False


def upward(tmp_path, pki, above, mode):
    """The state of a configured router that sends to `above`: joined to a T2, or standalone with the address of another router."""
    if mode == "t2":
        return joined(tmp_path, pki, above)[0]
    state = tmp_path / "state"
    files(state / "certs" / "efdi", NAME, make(NAME, pki["t2"]), pki["t2"])
    code, text, _ = configure(state, EDGE_MODE="standalone", PARTNER_NAMESPACE=NAME, NAMESPACE_PREFIX="xx/org/u1-inter", EDGE_LOCAL_PORTS=f"udp:{free_port()}",
                              ZENOH_FABRIC_ENDPOINT=f"tls/127.0.0.1:{above.tls}")
    assert code == 0, text
    return state


@pytest.mark.parametrize("mode", ["t2", "standalone"])
@pytest.mark.parametrize("buffer", ["5000", "0"])      # 0: the plain publisher, which filters at the source
def test_data_from_a_port_keeps_reaching_a_router_above_that_asks_for_more_than_this_router(tmp_path, pki, started, buffer, mode):
    """The router above subscribes xx/org/**. A first sample can leave before the filter closes, so the later ones are what count."""
    above = started.above(pki["t2"])
    state = upward(tmp_path, pki, above, mode)
    started(state, EDGE_BUFFER_SAMPLES=buffer)
    env = dict(line.split("=", 1) for line in (state / "edge.env").read_text().splitlines() if "=" in line and not line.startswith("#"))
    port = int(env["EDGE_LOCAL_PORTS"].rsplit(":", 1)[1])

    def raw():
        return sum(key.startswith(f"{TOP}/raw/") for key in above.seen)


    if mode == "t2":
        assert above.ready(pki, "gateway4"), logs(state)      # approved: before that nothing is sent
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as out:
        def send(count):
            for number in range(count):
                out.sendto(json.dumps({"id": str(number)}).encode(), ("127.0.0.1", port))
                time.sleep(0.3)

        end = time.monotonic() + 20
        while not raw() and time.monotonic() < end:
            send(1)
        assert raw(), logs(state)
        send(7)
        before = raw()
        send(10)
        time.sleep(1)
        assert raw() - before >= 9, (before, raw(), logs(state))


def test_no_sensor_data_leaves_before_the_gateway_approves(t2_router, pki):
    """The gateway commands only the routers a person approved."""
    above, state = t2_router
    env = dict(line.split("=", 1) for line in (state / "edge.env").read_text().splitlines() if "=" in line and not line.startswith("#"))
    port = int(env["EDGE_LOCAL_PORTS"].rsplit(":", 1)[1])

    def raw():
        return [key for key in above.seen if key.startswith(f"{TOP}/raw/")]

    def send(count):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as out:
            for number in range(count):
                out.sendto(json.dumps({"id": str(number)}).encode(), ("127.0.0.1", port))
                time.sleep(0.3)
    assert "refused" in above.send(pki, "u1-inter") and wait_for(lambda: f"{TOP}/_meta/streams" in above.seen, 20), logs(state)
    send(8)
    assert raw() == [] and "dropped" in logs(state), (raw(), logs(state))
    assert above.send(pki, "gateway4")["ok"]
    end = time.monotonic() + 20
    while not raw() and time.monotonic() < end:
        send(1)
    assert raw(), logs(state)
    held = above.send(pki, "gateway4", "hold")                      # the gateway removed it
    assert held["ok"] and held["was_open"] is True, held
    time.sleep(1.5)
    before = len(raw())
    assert "refused" in above.send(pki, "u1-inter")
    send(6)
    assert len(raw()) == before, logs(state)
    assert above.send(pki, "gateway4", "hold")["was_open"] is False
    assert above.send(pki, "gateway4")["ok"]                        # approved again
    end = time.monotonic() + 20
    while len(raw()) == before and time.monotonic() < end:
        send(1)
    assert len(raw()) > before, logs(state)


@pytest.mark.parametrize("mode", ["t2", "standalone"])
def test_a_local_publisher_declared_after_the_link_is_up_is_heard_above(tmp_path, pki, started, mode):
    """The same without the timing: here the router already knows what is asked above when the publisher appears."""
    above = started.above(pki["t2"])
    state = upward(tmp_path, pki, above, mode)
    started(state)
    env = dict(line.split("=", 1) for line in (state / "edge.env").read_text().splitlines() if "=" in line and not line.startswith("#"))
    here = open_client(f"tcp/127.0.0.1:{env['ZENOH_LOCAL_TCP_PORT']}")

    def linked():
        here.put(f"{TOP}/raw/plain", b"")
        return f"{TOP}/raw/plain" in above.seen

    assert wait_for(linked, 30), logs(state)
    publisher = here.declare_publisher(f"{TOP}/raw/declared")
    time.sleep(1)
    publisher.put(b"")
    assert wait_for(lambda: f"{TOP}/raw/declared" in above.seen, 5), logs(state)
    here.close()


def test_nothing_but_commands_comes_down(t2_router, pki):
    above, state = t2_router
    env = dict(line.split("=", 1) for line in (state / "edge.env").read_text().splitlines() if "=" in line and not line.startswith("#"))
    here = open_client(f"tcp/127.0.0.1:{env['ZENOH_LOCAL_TCP_PORT']}")
    came = []
    here.declare_subscriber(f"{TOP}/**", lambda sample: came.append(str(sample.key_expr)))
    time.sleep(1)
    for key in (f"{TOP}/raw/x", f"{TOP}/ctl/status", f"{TOP}/_meta/streams", "xx/org/u1-inter/b-edge/ctl/cmd", f"{TOP}/x/y"):
        above.session.put(key, b"from above")
    above.session.put(f"{TOP}/ctl/cmd", b"not a command")
    assert wait_for(lambda: f"{TOP}/ctl/cmd" in came, 10), logs(state)
    time.sleep(1)
    here.close()
    assert set(came) <= {f"{TOP}/ctl/cmd", f"{TOP}/ctl/status"}, came      # ctl/status: the answer to the junk, from this router itself
    assert came.count(f"{TOP}/ctl/status") <= 1, came


def test_a_router_of_a_gateway_takes_the_gateway_commands(tmp_path, pki, started):
    above = started.above(pki["efdi"])
    state = tmp_path / "state"
    files(state / "certs" / "efdi", NAME, make(NAME, pki["efdi"]), pki["efdi"])
    code, text, found = configure(state, EDGE_MODE="gateway", PARTNER_NAMESPACE=NAME, NAMESPACE_PREFIX="xx/org/u1-inter", EDGE_LOCAL_PORTS=f"udp:{free_port()}",
                                  ZENOH_FABRIC_ENDPOINT=f"tls/127.0.0.1:{above.tls}")
    assert code == 0 and "cannot manage" not in text, text
    started(state)
    assert above.ready(pki, "gateway1"), logs(state)
    assert "refused" in above.send(pki, "u1-inter-of-efdi")


# ── update ───────────────────────────────────────────────────────────────────

def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "core.autocrlf=false",
                           "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args], check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.strip()


@pytest.fixture
def releases(tmp_path):
    """A checkout of this router with tags to update to: v2 signed, v-unsigned, v-broken (signed, its command part does not start)."""
    if not shutil.which("ssh-keygen"):
        pytest.skip("needs ssh-keygen")
    origin = tmp_path / "release origin"
    ignore = shutil.ignore_patterns(".git", "__pycache__", "venv", ".env", "state", "*.pyc", "tests", "docs", ".pytest_cache", ".gitmodules", ".rtk", "generated*")
    shutil.copytree(ROOT, origin, ignore=ignore)
    (origin / ".gitignore").write_text("compose/generated/\n__pycache__/\n")
    git(origin, "init", "-q", "-b", "main")
    git(origin, "add", "-A", ".")
    git(origin, "commit", "-q", "-m", "v1")
    key = tmp_path / "signing key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True, stdin=subprocess.DEVNULL)
    clone = tmp_path / "router checkout"
    subprocess.run(["git", "clone", "-q", "-c", "core.autocrlf=false", str(origin), str(clone)], check=True, capture_output=True)
    if (ROOT / "compose" / "generated").is_dir():
        shutil.copytree(ROOT / "compose" / "generated", clone / "compose" / "generated")

    def release(tag, signed=True, change=None):
        if change:
            change(origin)
        else:
            (origin / "RELEASE").write_text(tag)
        git(origin, "add", "-A", ".")
        git(origin, "commit", "-q", "-m", tag)
        if signed:
            git(origin, "-c", "gpg.format=ssh", "-c", f"user.signingkey={key}", "tag", "-s", tag, "-m", tag)
        else:
            git(origin, "tag", "-a", tag, "-m", tag)
    public = (tmp_path / "signing key.pub").read_text().split()
    return clone, release, f'release@example.org namespaces="git" {public[0]} {public[1]}\n'


def test_an_update_goes_to_a_signed_tag_only_and_back_when_it_does_not_start(tmp_path, pki, started, releases):
    clone, release, allowed = releases
    release("v-unsigned", signed=False)
    release("v2")

    def broken(origin):
        (origin / "compose" / "control" / "edge_control.py").write_text("this is not Python\n")
    release("v-broken", change=broken)
    above = started.above(pki["t2"])
    edge = clone / "scripts" / "edge.py"
    state, _ = joined(tmp_path, pki, above, edge=edge, allowed_signers=allowed)
    started(state, edge=edge, EDGE_UPDATE_WAIT_S="30")
    assert above.ready(pki, "gateway4"), logs(state)
    first = git(clone, "rev-parse", "HEAD")
    for tag, reason in (("v-unsigned", "signed"), ("v-none", "no tag")):
        answer = above.send(pki, "gateway4", "update", {"to": tag}, wait=30)
        assert answer and answer["ok"] is False and reason in answer["error"], (answer, logs(state))
    assert git(clone, "rev-parse", "HEAD") == first
    # A change made by hand on the router is never thrown away: the update is refused and says why.
    (clone / "README.md").write_text("changed by hand")
    answer = above.send(pki, "gateway4", "update", {"to": "v2"}, wait=30)
    assert answer and answer["ok"] is False and "local changes" in answer["error"], (answer, logs(state))
    assert git(clone, "rev-parse", "HEAD") == first and (clone / "README.md").read_text() == "changed by hand"
    git(clone, "checkout", "--", "README.md")

    def outcome(tag):
        answer = above.send(pki, "gateway4", "status", wait=2)
        last = (answer or {}).get("last_update") or {}
        return last if last.get("state") == "done" and last.get("to") == tag else None

    answer = above.send(pki, "gateway4", "update", {"to": "v2"}, wait=30)
    assert answer and answer["ok"] and answer["started"], (answer, logs(state))
    assert wait_for(lambda: outcome("v2"), 90), logs(state)
    assert outcome("v2")["rc"] == 0 and (clone / "RELEASE").read_text() == "v2"
    second = git(clone, "rev-parse", "HEAD")

    answer = above.send(pki, "gateway4", "update", {"to": "v-broken"}, wait=30)
    assert answer and answer["ok"], (answer, logs(state))
    assert wait_for(lambda: outcome("v-broken"), 120), logs(state)
    assert outcome("v-broken")["rc"] != 0 and git(clone, "rev-parse", "HEAD") == second
    assert above.ready(pki, "gateway4"), logs(state)

    answer = above.send(pki, "gateway4", "update", {"to": "v-unsigned"}, wait=30)
    assert answer["ok"] is False
    answer = above.send(pki, "gateway4", "update", {"rollback": True}, wait=30)
    assert answer and answer["ok"] and answer["started"], (answer, logs(state))
    assert wait_for(lambda: outcome("rollback"), 90), logs(state)
    assert outcome("rollback")["rc"] == 0 and git(clone, "rev-parse", "HEAD") == first
    # and forward again from there
    answer = above.send(pki, "gateway4", "update", {"to": "v2"}, wait=30)
    assert answer and answer["ok"], (answer, logs(state))
    assert wait_for(lambda: git(clone, "rev-parse", "HEAD") == second and outcome("v2"), 90), logs(state)


def test_an_update_from_this_machine_is_the_same_as_the_command(tmp_path, pki, started, releases):
    """For a machine that updates its routers itself (ansible, Semaphore). It waits for the end, and says how it ended with its exit code."""
    clone, release, allowed = releases
    release("v-unsigned", signed=False)
    release("v2")
    release("v-broken", change=lambda origin: (origin / "compose" / "control" / "edge_control.py").write_text("this is not Python\n"))
    above = started.above(pki["t2"])
    edge = clone / "scripts" / "edge.py"
    state, _ = joined(tmp_path, pki, above, edge=edge)      # nobody gave this router signers: the one who asks does
    signers = tmp_path / "signers"
    signers.write_text(allowed)

    def update(*words, **env):
        done = subprocess.run([sys.executable, str(edge), "update", *words], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=200,
                              env=clean_env(EDGE_ENV_FILE=str(state / "edge.env"), **env))
        return done.returncode, done.stdout + done.stderr
    ours = {"EFDI_ALLOWED_SIGNERS": str(signers)}
    first = git(clone, "rev-parse", "HEAD")
    code, text = update("--to", "v2", "--yes", **ours)
    assert code and "does not run" in text and not (state / "request.json").exists() and git(clone, "rev-parse", "HEAD") == first, text
    started(state, edge=edge, EDGE_UPDATE_WAIT_S="30")
    assert above.ready(pki, "gateway4"), logs(state)
    for words, env, reason in ((("--to", "v-unsigned"), ours, "signed"), (("--to", "v2"), {}, "signe"), ((), ours, "--to")):
        code, text = update(*words, **env)
        assert code and reason in text and git(clone, "rev-parse", "HEAD") == first, text
    code, text = update("--to", "v2", "--yes", **ours)
    second = git(clone, "rev-parse", "HEAD")
    assert code == 0 and "v2" in text and second != first and (state / "deployed-commit").read_text().strip() == second, text + logs(state)
    code, text = update("--to", "v2", **ours)
    assert code == 0 and "Already" in text, text
    code, text = update("--to", "v-broken", **ours)
    assert code and "back on the version before" in text and git(clone, "rev-parse", "HEAD") == second, text + logs(state)
    assert (state / "deployed-commit").read_text().strip() == second and above.ready(pki, "gateway4"), logs(state)


# ── small things that must not come back ─────────────────────────────────────

def test_the_parts_are_listed_without_signalling_a_process(tmp_path, monkeypatch):
    """os.kill(pid, 0) is Ctrl-C on Windows, not a question."""
    sys.path.insert(0, str(ROOT / "compose"))
    sys.path.insert(0, str(ROOT / "compose" / "control"))
    import presence
    (tmp_path / "parts.json").write_text(json.dumps({"router": 1, "data-ports": 2, "commands": 3, "presence": 4}))
    monkeypatch.setattr(presence, "PARTS_FILE", str(tmp_path / "parts.json"), raising=False)
    monkeypatch.setattr(os, "kill", lambda *a: pytest.fail("a process was signalled"))
    assert presence._live_services() == {"zenoh", "edge-udp-ingress", "edge-control"}


def test_no_sensor_port_stays_none_when_the_questions_are_answered_again(tmp_path):
    for _ in range(2):
        env = clean_env(EDGE_ENV_FILE=str(tmp_path / "edge.env"), POD_STATE_DIR=str(tmp_path), EFDI_INSTALL_UNATTENDED="1", PARTNER_NAMESPACE=NAME,
                        ZENOH_LOCAL_TCP_PORT=str(free_port(socket.SOCK_STREAM)), EDGE_LOCAL_PORTS="udp:50020", **({} if (tmp_path / "edge.env").exists() else {"UDP_INGRESS_PORT": "none"}))
        done = subprocess.run([sys.executable, str(EDGE), "configure"], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)
        assert done.returncode == 0, done.stdout + done.stderr
    assert "UDP_INGRESS_PORT=none\n" in (tmp_path / "edge.env").read_text()


# ── the certificate from a real CA ───────────────────────────────────────────

def test_the_token_makes_the_certificate_and_commands_work_after_its_renewal(tmp_path, pki, started):
    if not (os.environ.get("EFDI_E2E") and shutil.which("docker")):
        pytest.skip("needs docker and EFDI_E2E=1")
    name, port = f"edge-t2ca-{os.getpid()}", free_port(socket.SOCK_STREAM)
    subprocess.run(["docker", "run", "-d", "--name", name, "-p", f"127.0.0.1:{port}:9000", "-e", "DOCKER_STEPCA_INIT_NAME=t2", "-e", "DOCKER_STEPCA_INIT_DNS_NAMES=localhost,127.0.0.1",
                    "-e", "DOCKER_STEPCA_INIT_PASSWORD=made-up", "smallstep/step-ca:0.30.2"], check=True, capture_output=True)

    def step(*args):
        return subprocess.run(["docker", "exec", name, "sh", "-c", " ".join(args)], capture_output=True, text=True)

    def made(subject, *more):
        return step("step ca token", subject, "--provisioner admin --password-file /home/step/secrets/password --ca-url https://localhost:9000", *more).stdout.strip()
    try:
        assert wait_for(lambda: step("step ca health").returncode == 0, 30)
        root = step("cat /home/step/certs/root_ca.crt").stdout
        certs = tmp_path / "above certs"
        certs.mkdir()
        inside = step("cd /tmp && step ca certificate upstream u.crt u.key --san upstream --san 127.0.0.1 --provisioner admin --provisioner-password-file /home/step/secrets/password "
                      "--ca-url https://localhost:9000 -f")
        assert inside.returncode == 0, inside.stderr
        for local, remote in (("upstream-cert.pem", "u.crt"), ("upstream-key.pem", "u.key")):
            (certs / local).write_text(step(f"cat /tmp/{remote}").stdout)
        (certs / "efdi-ca-root.pem").write_text(root)
        above = Above.__new__(Above)
        # the router above, with the certificates of the real CA
        tls, plain = free_port(socket.SOCK_STREAM), free_port(socket.SOCK_STREAM)
        config = zenoh.Config()
        for key, value in (("mode", "router"), ("listen/endpoints", [f"tls/127.0.0.1:{tls}", f"tcp/127.0.0.1:{plain}"]), ("scouting/multicast/enabled", False),
                           ("transport/link/tls", {"root_ca_certificate": (certs / "efdi-ca-root.pem").as_posix(), "listen_certificate": (certs / "upstream-cert.pem").as_posix(),
                                                   "listen_private_key": (certs / "upstream-key.pem").as_posix(), "enable_mtls": True})):
            config.insert_json5(key, json.dumps(value))
        above.router, above.container, above.tls = zenoh.open(config), None, tls
        above.session = open_client(f"tcp/127.0.0.1:{plain}")
        above.answers, above.seen, above.counter = [], [], int(time.time() * 1000)
        above.session.declare_subscriber("xx/org/**", above._heard)
        der = hashlib.sha256(ssl.PEM_cert_to_DER_cert(root)).hexdigest()
        # From here on the CA gives 90 seconds (plus the minute it dates back): the router's certificate is due for renewal 40 seconds after it is made.
        assert step("step ca provisioner update admin --x509-min-dur=20s --x509-default-dur=90s").returncode == 0
        subprocess.run(["docker", "restart", name], check=True, capture_output=True)
        assert wait_for(lambda: step("step ca health").returncode == 0, 30)
        token = made(NAME)
        path = join_file(tmp_path / "a.join.json", pki, tls, ca_url=f"https://127.0.0.1:{port}", ca_fingerprint=der, token=token,
                         signers=[{"ca": root, "names": ["u1-inter"]}, {"ca": pem(pki["efdi"][0]), "pattern": "gateway[0-9]+"}])
        state = tmp_path / "state dir"
        code, text, _ = configure(state, "--join", str(path), EDGE_LOCAL_PORTS=f"udp:{free_port()}")
        assert code == 0, text
        assert "token" not in json.loads(path.read_text()) and token not in text
        certificate = state / "certs" / "efdi" / f"{NAME}-cert.pem"
        first = certificate.read_bytes()
        assert configure(state, "--join", str(path), EDGE_LOCAL_PORTS=f"udp:{free_port()}")[0] == 0      # again: the certificate is there
        time.sleep(45)
        started(state)
        try:
            assert wait_for(lambda: certificate.read_bytes() != first, 30), logs(state)
            time.sleep(8)
            assert above.ready(pki, "gateway4"), logs(state)
        finally:
            above.close()
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
