"""scripts/edge.py: the edge router on Windows, macOS and any Linux, without Docker or a shell. The same tests run on all three (GitHub workflow "platforms")."""
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from test_data_doors import aartos, free_port, lists_no_ports, wait_for  # noqa: F401 - aartos is a fixture

ROOT = Path(__file__).resolve().parents[1]
EDGE = ROOT / "scripts" / "edge.py"


def install(state, **answers):
    env = {**{k: v for k, v in os.environ.items() if not k.startswith(("EDGE_", "EFDI_", "UDP_", "ZENOH_", "PARTNER_", "NAMESPACE_"))},
           "EFDI_INSTALL_UNATTENDED": "1", "POD_STATE_DIR": str(state), "EDGE_ENV_FILE": str(state / "edge.env"), "PARTNER_NAMESPACE": "a-edge", "NAMESPACE_PREFIX": "xx/org",
           "UDP_INGRESS_PORT": "none", "EDGE_LOCAL_PORTS": "", "ZENOH_LOCAL_TCP_PORT": str(free_port(socket.SOCK_STREAM)), **answers}
    done = subprocess.run([sys.executable, str(EDGE), "configure"], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)
    file = state / "edge.env"
    found = dict(line.split("=", 1) for line in file.read_text().splitlines() if "=" in line and not line.startswith("#")) if file.exists() else {}
    return done.returncode, done.stdout + done.stderr, found


def test_the_answers_become_settings_and_a_router_without_open_ports(tmp_path):
    port, inside = free_port(), free_port()
    code, text, found = install(tmp_path, UDP_INGRESS_PORT=str(port), UDP_INGRESS_BIND="127.0.0.1", UDP_INGRESS_ALLOW_SOURCE="127.0.0.0/8", EDGE_LOCAL_PORTS=str(inside))
    assert code == 0, text
    assert (found["EDGE_MODE"], found["UDP_INGRESS_PORT"], found["EDGE_LOCAL_PORTS"]) == ("standalone", str(port), f"udp:{inside}")
    router = (tmp_path / "zenoh" / "config.json5").read_text()
    assert "0.0.0.0" not in router.split("connect:")[0].split("listen:")[1] and "${" not in router and "endpoints: []" in router
    assert "xx/org/a-edge/**" in router
    assert ("firewall.py --settings" in text) == (sys.platform == "linux")


@pytest.mark.parametrize("answers,reason", [
    ({"UDP_INGRESS_PORT": "443"}, "belongs to the system"), ({}, "no port"), ({"UDP_INGRESS_PORT": "50000"}, "UDP_INGRESS_ALLOW_SOURCE"),
    ({"EDGE_LOCAL_PORTS": "aartos:54664", "PARTNER_NAMESPACE": "a-gateway"}, "-edge"), ({"EDGE_LOCAL_PORTS": "aartos:54664", "EDGE_MODE": "gateway"}, "ZENOH_FABRIC_ENDPOINT"),
    ({"EDGE_LOCAL_PORTS": "aartos:54664", "EDGE_MODE": "lab"}, "1 or 2"),
    ({"EDGE_LOCAL_PORTS": "aartos:54664", "ZENOH_FABRIC_ENDPOINT": "tcp/192.0.2.1:7447"}, "tls/"),
    ({"EDGE_LOCAL_PORTS": "aartos:54664", "ZENOH_FABRIC_ENDPOINT": "tls/192.0.2.1:7447"}, "certificate")])
def test_a_wrong_answer_ends_it_with_the_reason_and_writes_nothing(tmp_path, answers, reason):
    code, text, found = install(tmp_path, **answers)
    assert code == 2 and reason in text and "Traceback" not in text and not found, text


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for pip is a shell script")
def test_an_environment_that_was_only_half_made_is_made_again(tmp_path):
    """Debian without python3-venv leaves an environment without pip, and the next run failed on it for good."""
    root = tmp_path / "edge"
    (root / "scripts").mkdir(parents=True)
    shutil.copytree(ROOT / "compose" / "control", root / "compose" / "control")
    shutil.copy(EDGE, root / "scripts" / "edge.py")
    (root / "transformer").mkdir()
    (root / "transformer" / "main.py").touch()
    (root / "compose" / "requirements.lock").write_text("no-such-package-for-this-test ===== 1\n")      # it ends there, without the internet

    def run(blocker="pass"):
        code = f"import runpy, sys; {blocker}; sys.argv = ['edge.py', 'install']; runpy.run_path({str(root / 'scripts' / 'edge.py')!r}, run_name='__main__')"
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        assert done.returncode == 2 and "Traceback" not in done.stderr, done.stderr
        return done.stderr
    assert "python3-venv" in run("sys.modules['ensurepip'] = None") and not (root / "compose" / "venv").exists()
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(root / "compose" / "venv")], check=True)
    assert "No module named pip" not in run()
    assert subprocess.run([root / "compose" / "venv" / "bin" / "python", "-m", "pip", "--version"], capture_output=True).returncode == 0


def test_through_a_t2_it_needs_the_join_file(tmp_path):
    """Without one it takes no command, so the gateway could never approve it and it would never send."""
    certs = tmp_path / "certs"
    identities(certs, "a-edge")
    code, text, found = install(tmp_path, EDGE_LOCAL_PORTS=f"udp:{free_port()}", ZENOH_FABRIC_ENDPOINT="tls/192.0.2.1:7447", EFDI_CERT_DIR=str(certs),
                                EDGE_MODE="stack", EDGE_PARENT="2")
    assert code == 2 and "--join" in text and not found, text


def test_in_a_stack_it_sends_everything_up_and_says_who_manages_it(tmp_path):
    certs, inside = tmp_path / "certs", free_port()
    identities(certs, "a-edge")
    code, text, found = install(tmp_path, EDGE_LOCAL_PORTS=f"udp:{inside}", ZENOH_FABRIC_ENDPOINT="tls/192.0.2.1:7447", EFDI_CERT_DIR=str(certs), EDGE_MODE="1")
    assert code == 0 and found["EDGE_MODE"] == "gateway", text
    assert "EDGE_REQUIRE_ENROLLED" not in found and "until the gateway approves" in text and "Signed commands of the gateway" in text
    code, text, found = install(tmp_path, EDGE_LOCAL_PORTS=f"udp:{inside}", EDGE_MODE="2", ZENOH_FABRIC_ENDPOINT="")
    assert code == 0 and found["EDGE_MODE"] == "standalone" and "until the gateway approves" not in text, text


@pytest.mark.parametrize("change,kept", [({}, True), ({"PARTNER_NAMESPACE": "b-edge"}, False), ({"NAMESPACE_PREFIX": "xx/other"}, False)])
def test_an_approval_does_not_go_with_the_machine_to_another_name(tmp_path, change, kept):
    certs, inside = tmp_path / "certs", free_port()
    identities(certs, "a-edge", "b-edge")
    answers = {"EDGE_LOCAL_PORTS": f"udp:{inside}", "ZENOH_FABRIC_ENDPOINT": "tls/192.0.2.1:7447", "EFDI_CERT_DIR": str(certs), "EDGE_MODE": "gateway"}
    assert install(tmp_path, **answers)[0] == 0
    counter = next(tmp_path.rglob("zenoh/config.json5")).parents[1] / "edge-control.counter"
    counter.write_text("7")
    code, text, _ = install(tmp_path, **answers, **change)
    assert code == 0 and counter.exists() == kept, text


@pytest.mark.skipif(lists_no_ports(), reason="Wine lists no ports")
def test_a_person_gets_the_aartos_on_this_machine_offered(tmp_path, aartos):  # noqa: F811
    port = aartos()
    env = {**{k: v for k, v in os.environ.items() if not k.startswith(("EDGE_", "EFDI_", "UDP_", "ZENOH_", "PARTNER_", "NAMESPACE_"))},
           "POD_STATE_DIR": str(tmp_path), "EDGE_ENV_FILE": str(tmp_path / "edge.env")}
    done = subprocess.run([sys.executable, str(EDGE), "configure"], capture_output=True, text=True, env=env, input="2\na-edge\nxx/org\nnone\n\n\n", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"aartos:{port}" in (tmp_path / "edge.env").read_text()


def test_a_managed_router_of_install_sh_is_not_started_a_second_time(tmp_path):
    (tmp_path / "edge.env").write_text(f"EDGE_MODE=gateway\nPOD_STATE_DIR={tmp_path}\n")
    done = subprocess.run([sys.executable, str(EDGE), "run"], capture_output=True, text=True, timeout=30, env={**os.environ, "EDGE_ENV_FILE": str(tmp_path / "edge.env")})
    assert done.returncode == 2 and "install" in done.stderr


def test_started_with_a_python_without_the_packages_it_names_the_right_one(tmp_path):
    install(tmp_path, EDGE_LOCAL_PORTS=f"udp:{free_port()}")
    done = subprocess.run([sys.executable, "-S", str(EDGE), "run"], capture_output=True, text=True, timeout=30, env={**os.environ, "EDGE_ENV_FILE": str(tmp_path / "edge.env"), "PYTHONPATH": ""})
    assert done.returncode == 2 and "venv" in done.stderr and "Traceback" not in done.stderr


@pytest.fixture
def running(tmp_path):
    """The whole router, started the way a person starts it."""
    started = []

    def go(**answers):
        code, text, found = install(tmp_path, **answers)
        assert code == 0, text
        env = {**os.environ, "EDGE_ENV_FILE": str(tmp_path / "edge.env"), "EDGE_PULL_QUIET_S": "1"}
        process = subprocess.Popen([sys.executable, str(EDGE), "run"], env=env, stdout=open(tmp_path / "run.txt", "w"), stderr=subprocess.STDOUT)
        started.append(process)
        return process, int(found["ZENOH_LOCAL_TCP_PORT"])
    yield go
    for process in started:
        process.kill()
        process.wait(10)


def client(port):
    import zenoh
    config = zenoh.Config()
    for key, value in (("mode", "client"), ("connect/endpoints", [f"tcp/127.0.0.1:{port}"]), ("scouting/multicast/enabled", False)):
        config.insert_json5(key, json.dumps(value))
    end = time.monotonic() + 30
    while True:
        try:
            return zenoh.open(config)
        except Exception:
            if time.monotonic() > end:
                raise
            time.sleep(0.3)


def test_from_a_program_on_this_machine_to_a_finished_track_and_nothing_stays_after_a_kill(running, aartos, tmp_path):  # noqa: F811
    drone = {"startTime": 1700000000.0, "data": {"antennas": [], "trackings": [{"trackID": 42, "positionValid": True, "latitude": 54.5, "longitude": 25.25, "alertLevel": "warning"}]}}
    process, port = running(EDGE_LOCAL_PORTS=f"aartos:{aartos(stream_works=False, sample=drone)}")
    session, seen = client(port), []
    heard = session.declare_subscriber("xx/org/a-edge/**", lambda sample: seen.append((str(sample.key_expr), bytes(sample.payload.to_bytes()))))
    logs = lambda: "\n".join(f"== {f.name}\n{f.read_text()[-800:]}" for f in (tmp_path / "logs").glob("*.log"))      # noqa: E731
    assert wait_for(lambda: any(key.endswith("/tracks/v1") and b"54.5" in value for key, value in seen), 40), logs()
    heard.undeclare()
    session.close()
    process.kill()                                     # not a clean stop: the parts must still end, or the next start finds the ports taken
    process.wait(10)

    def free():
        with socket.socket() as probe:
            return probe.connect_ex(("127.0.0.1", port)) != 0
    assert wait_for(free, 10)


def test_a_sensor_that_sends_cot_becomes_a_track_too(running, tmp_path):
    from test_data_doors import COT, send
    inside = free_port()
    _, port = running(EDGE_LOCAL_PORTS=f"udp:{inside}")
    session, seen = client(port), []
    heard = session.declare_subscriber("xx/org/a-edge/**/tracks/v1", lambda sample: seen.append(bytes(sample.payload.to_bytes())))

    def arrived():
        send(inside, COT)
        time.sleep(0.3)
        return any(b"54.5" in value for value in seen)
    assert wait_for(arrived, 40), "\n".join(f"== {f.name}\n{f.read_text()[-800:]}" for f in (tmp_path / "logs").glob("*.log"))
    heard.undeclare()
    session.close()


def identities(folder, *names):
    """A CA and one certificate for each name, as files of the kind the router expects."""
    import datetime
    import ipaddress
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    now, day = datetime.datetime.now(datetime.UTC), datetime.timedelta(days=1)

    def issue(name, key, issuer, signer, *extensions):
        builder = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])).issuer_name(issuer)
                   .public_key(key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(now - day).not_valid_after(now + day))
        for extension in extensions:
            builder = builder.add_extension(extension, isinstance(extension, x509.BasicConstraints))
        return builder.sign(signer, hashes.SHA256())
    folder.mkdir(parents=True)
    ca_key, ca_name = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "test-ca")])
    root = issue("test-ca", ca_key, ca_name, ca_key, x509.BasicConstraints(True, None))
    (folder / "efdi-ca-root.pem").write_bytes(root.public_bytes(serialization.Encoding.PEM))
    for name in names:
        key = ec.generate_private_key(ec.SECP256R1())
        leaf = issue(name, key, ca_name, ca_key, x509.BasicConstraints(False, None), x509.SubjectAlternativeName([x509.DNSName(name), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                     x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH, x509.ExtendedKeyUsageOID.CLIENT_AUTH]))
        (folder / f"{name}-cert.pem").write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
        (folder / f"{name}-key.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


def test_with_a_certificate_it_sends_its_own_data_and_only_that_to_another_router(running, tmp_path):
    import zenoh
    certs, inside, upstream = tmp_path / "certs", free_port(), free_port(socket.SOCK_STREAM)
    identities(certs, "a-edge", "upstream")
    config = zenoh.Config()
    file = lambda name: (certs / name).as_posix()      # noqa: E731
    for key, value in (("mode", "router"), ("listen/endpoints", [f"tls/127.0.0.1:{upstream}"]), ("scouting/multicast/enabled", False),
                       ("transport/link/tls", {"root_ca_certificate": file("efdi-ca-root.pem"), "listen_certificate": file("upstream-cert.pem"),
                                               "listen_private_key": file("upstream-key.pem"), "enable_mtls": True})):
        config.insert_json5(key, json.dumps(value))
    other, seen = zenoh.open(config), []
    heard = other.declare_subscriber("xx/org/**", lambda sample: seen.append(str(sample.key_expr)))
    try:
        _, port = running(EDGE_LOCAL_PORTS=f"udp:{inside}", ZENOH_FABRIC_ENDPOINT=f"tls/127.0.0.1:{upstream}", EFDI_CERT_DIR=str(certs))
        session = client(port)

        def one():
            session.put("xx/org/b-edge/raw/x", b"of another router")
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sensor:
                sensor.sendto(b"hello", ("127.0.0.1", inside))
            time.sleep(0.2)
            return "xx/org/a-edge/raw/udp/ingress" in seen
        assert wait_for(one, 30), "\n".join(f.read_text()[-600:] for f in (tmp_path / "logs").glob("*.log"))
        assert not [key for key in seen if not key.startswith("xx/org/a-edge/")]
        came = []
        here = session.declare_subscriber("xx/org/a-edge/**", lambda sample: came.append(bytes(sample.payload)))

        def back():
            other.put("xx/org/a-edge/raw/x", b"to this router")
            other.put("xx/org/b-edge/raw/x", b"of another router")
            one()                                    # a sample of its own shows that the subscription works
            return len(came) > 5
        assert wait_for(back)
        print("CAME", set(came))
        assert not {b"to this router", b"of another router"} & set(came)
        here.undeclare()
        session.close()
    finally:
        heard.undeclare()
        other.close()


def test_a_part_that_ends_by_itself_does_not_crash(tmp_path):
    """Its input is still open then. A thread inside sys.stdin's buffer aborts the interpreter: a core dump of 30 MB for each stop."""
    program = tmp_path / "program.py"
    program.write_text("import time\ntime.sleep(0.5)\nraise SystemExit(3)\n")
    child = subprocess.Popen([sys.executable, str(EDGE), "part", "a-part", str(program)], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    code = child.wait(timeout=60)
    assert code == 3, child.stderr.read().decode()


def test_a_part_that_dies_is_started_again(running, tmp_path):
    inside = free_port()
    process, port = running(EDGE_LOCAL_PORTS=f"udp:{inside}")
    pids = tmp_path / "parts.json"
    assert wait_for(lambda: pids.exists() and "data-ports" in json.loads(pids.read_text() or "{}"), 20)
    first = json.loads(pids.read_text())["data-ports"]
    os.kill(first, 9 if sys.platform != "win32" else 15)
    assert wait_for(lambda: json.loads(pids.read_text() or "{}").get("data-ports", first) != first, 20)
    assert process.poll() is None


def test_the_start_with_the_machine_is_a_file_the_system_accepts(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    import edge
    told = edge.at_start(tmp_path)
    (file,) = tmp_path.iterdir()
    assert str(file) in told and "edge.py" in file.read_text(encoding="utf-8-sig")
    # After a second join the router of before still runs: "enable --now" left it with its old certificate and address.
    again = {"linux": "systemctl restart efdi-edge", "darwin": "launchctl bootout", "win32": "Stop-ScheduledTask"}[sys.platform]
    assert again in told + file.read_text(encoding="utf-8-sig")
    checker = {"linux": ["systemd-analyze", "verify", str(file)], "darwin": ["plutil", "-lint", str(file)]}.get(sys.platform)
    if checker and shutil.which(checker[0]):
        monkeypatch.setattr(edge, "VENV", Path(sys.executable))
        edge.at_start(tmp_path)
        done = subprocess.run(checker, capture_output=True, text=True)
        assert done.returncode == 0, done.stdout + done.stderr


# ── The certificate from a step-ca: asked for once with a token, renewed by the router itself ──

@pytest.fixture(scope="module")
def ca(tmp_path_factory):
    """A real step-ca in a container."""
    if not shutil.which("docker") or not os.environ.get("EFDI_E2E"):
        pytest.skip("needs docker and EFDI_E2E=1")
    image, name, port = "smallstep/step-ca:0.30.2", f"edge-ca-{os.getpid()}", free_port(socket.SOCK_STREAM)
    subprocess.run(["docker", "run", "-d", "--name", name, "-p", f"127.0.0.1:{port}:9000", "-e", "DOCKER_STEPCA_INIT_NAME=test", "-e", "DOCKER_STEPCA_INIT_DNS_NAMES=localhost,127.0.0.1",
                    "-e", "DOCKER_STEPCA_INIT_PASSWORD=made-up", image], check=True, capture_output=True)

    def step(*args):
        return subprocess.run(["docker", "exec", name, "step", *args], capture_output=True, text=True)
    try:
        assert wait_for(lambda: step("ca", "health").returncode == 0, 30)
        fingerprint = step("certificate", "fingerprint", "/home/step/certs/root_ca.crt").stdout.strip()

        def token(subject):
            done = subprocess.run(["docker", "exec", name, "sh", "-c", f"step ca token {subject} --provisioner admin --password-file /home/step/secrets/password --ca-url https://localhost:9000"],
                                  capture_output=True, text=True)
            return done.stdout.strip()
        yield f"https://127.0.0.1:{port}", fingerprint, token
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def test_the_certificate_is_asked_for_and_renewed(ca, tmp_path):
    sys.path.insert(0, str(ROOT / "scripts"))
    import step_ca
    url, fingerprint, token = ca
    with pytest.raises(ValueError, match="fingerprint"):
        step_ca.request(url, "0" * 64, token("a-edge"), "a-edge", tmp_path)
    with pytest.raises(ValueError, match="refused"):
        step_ca.request(url, fingerprint, "not-a-token", "a-edge", tmp_path)
    assert not list(tmp_path.iterdir())
    step_ca.request(url, fingerprint, token("a-edge"), "a-edge", tmp_path)
    cert, key, root = tmp_path / "a-edge-cert.pem", tmp_path / "a-edge-key.pem", tmp_path / "efdi-ca-root.pem"
    before, secret = cert.read_bytes(), key.read_bytes()
    assert sys.platform == "win32" or key.stat().st_mode & 0o777 == 0o600
    assert step_ca.renew([url], root, cert, key) is False                                # still fresh
    assert step_ca.renew(["https://127.0.0.1:9", url], root, cert, key, now=time.time() + 20 * 3600) is True      # the first CA does not answer
    assert cert.read_bytes() != before and key.read_bytes() == secret
    step_ca.check(root, cert, key, "a-edge")
    with pytest.raises(ValueError, match="b-edge"):
        step_ca.check(root, cert, key, "b-edge")


@pytest.mark.parametrize("answer", [b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}", b"not http at all\r\n\r\n", b"HTTP/1.1 200 OK\r\nContent-Length: 90\r\n\r\n{", b"",
                                    b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n[]", b"HTTP/1.1 200 OK\r\nContent-Length: 15\r\n\r\n{\"crt\": \"none\"}"])
def test_a_wrong_answer_of_the_ca_keeps_the_old_certificate_and_the_router(tmp_path, answer):
    """The renewal runs inside the process that holds the router: it must never end it."""
    import ssl
    identities(tmp_path / "certs", "a-edge", "ca-host")
    file = lambda name: str(tmp_path / "certs" / name)      # noqa: E731
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(file("ca-host-cert.pem"), file("ca-host-key.pem"))
    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        with context.wrap_socket(listener.accept()[0], server_side=True) as connection:
            asked = b""
            while not asked.endswith(b"{}"):         # all of it: closing with unread data would cut the answer off
                asked += connection.recv(65536)
            connection.sendall(answer)
    threading.Thread(target=serve, daemon=True).start()
    spec = importlib.util.spec_from_file_location("edge", EDGE)
    edge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(edge)
    sys.path.insert(0, str(ROOT / "scripts"))
    import step_ca
    before, renew = Path(file("a-edge-cert.pem")).read_bytes(), step_ca.renew
    step_ca.renew = lambda *args: renew(*args, now=time.time() + 23 * 3600)
    try:
        assert edge.renewed({"EFDI_CERT_DIR": str(tmp_path / "certs"), "PARTNER_NAMESPACE": "a-edge", "EFDI_STEP_CA_URL": f"https://127.0.0.1:{listener.getsockname()[1]}"}) is False
    finally:
        step_ca.renew = renew
        listener.close()
    assert Path(file("a-edge-cert.pem")).read_bytes() == before


# ── A CA that is away for a moment (it restarts when an edge is added or removed): the request waits for it, within a limit ──

class LateCa:
    """A stand-in step-ca on a port that opens after `late` seconds. `sign`: "issue", "refuse" or "drop" (read the request and hang up)."""

    def __init__(self, folder, late=0.0, sign="issue", server_of=None):
        from test_edge_managed import files, fingerprint, make
        self.root = make("ca")
        self.fingerprint, self.sign, self.asked = fingerprint(self.root), sign, []
        files(folder, "server", make("server", server_of or self.root))
        self.files = (folder / "server-cert.pem", folder / "server-key.pem")
        self.port = free_port(socket.SOCK_STREAM)
        self.url = f"https://127.0.0.1:{self.port}"
        self.server = None
        self.timer = threading.Timer(late, self._open)
        self.timer.start()

    def _open(self):
        import ssl
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from socketserver import TCPServer
        ca = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                from test_edge_managed import pem
                ca.asked.append("root")
                self.answer(200, {"ca": pem(ca.root[0])})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                ca.asked.append("sign")
                if ca.sign == "drop":
                    self.close_connection = True
                elif ca.sign == "refuse":
                    self.answer(401, {})
                else:
                    self.answer(201, {"certChain": [ca.issue(body["csr"])]})

            def log_message(self, *args):
                pass

        class Server(HTTPServer):
            server_bind = TCPServer.server_bind      # without a DNS question for its own name

            def handle_error(self, request, address):
                pass
        server = Server(("127.0.0.1", self.port), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*self.files)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        self.server = server
        threading.Thread(target=server.serve_forever, daemon=True).start()

    def issue(self, request):
        import datetime
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        csr = x509.load_pem_x509_csr(request.encode())
        start = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1)
        cert = (x509.CertificateBuilder().subject_name(csr.subject).issuer_name(self.root[0].subject).public_key(csr.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(start).not_valid_after(start + datetime.timedelta(days=1))
                .sign(self.root[1], hashes.SHA256()))
        return cert.public_bytes(serialization.Encoding.PEM).decode()

    def close(self):
        self.timer.cancel()
        self.timer.join()
        if self.server:
            self.server.shutdown()
            self.server.server_close()


@pytest.fixture
def step(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import step_ca
    return step_ca


@pytest.fixture
def late_ca(tmp_path):
    made = []

    def make_ca(**kwargs):
        made.append(LateCa(tmp_path / "server", **kwargs))
        return made[-1]
    yield make_ca
    for one in made:
        one.close()


def test_a_ca_that_is_away_for_some_seconds_is_waited_for(step, late_ca, tmp_path):
    ca = late_ca(late=3)
    step.request(ca.url, ca.fingerprint, "token", "a-edge", tmp_path / "certs")
    assert ca.asked == ["root", "sign"]
    step.check(tmp_path / "certs" / "efdi-ca-root.pem", tmp_path / "certs" / "a-edge-cert.pem", tmp_path / "certs" / "a-edge-key.pem", "a-edge")


def test_the_wait_for_the_ca_has_a_limit(step, tmp_path, monkeypatch):
    monkeypatch.setattr(step, "WAIT_S", 3, raising=False)
    started = time.monotonic()
    with pytest.raises(OSError):
        step.request(f"https://127.0.0.1:{free_port(socket.SOCK_STREAM)}", "0" * 64, "token", "a-edge", tmp_path)
    assert 1.5 < time.monotonic() - started < 10


@pytest.mark.parametrize("sign,error", [("refuse", ValueError), ("drop", OSError)])
def test_the_token_is_not_sent_twice_once_the_ca_has_it(step, late_ca, tmp_path, sign, error):
    ca = late_ca(sign=sign)
    time.sleep(0.5)
    with pytest.raises(error):
        step.request(ca.url, ca.fingerprint, "token", "a-edge", tmp_path / "certs")
    assert ca.asked == ["root", "sign"]


def test_a_certificate_error_is_not_waited_out(step, late_ca, tmp_path):
    from test_edge_managed import make
    ca = late_ca(server_of=make("another-ca"))
    time.sleep(0.5)
    started = time.monotonic()
    with pytest.raises(OSError, match="CERTIFICATE_VERIFY_FAILED"):
        step.request(ca.url, ca.fingerprint, "token", "a-edge", tmp_path / "certs")
    assert ca.asked == ["root"] and time.monotonic() - started < 5
