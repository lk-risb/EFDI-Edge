"""EFDI_RENEW_URLS: a router that may not reach a CA gets its next certificate from an efdi-join service, over a new key."""
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[1]
ROUTER = next(line.split()[-1] for line in (ROOT / "compose/docker-compose.yml").read_text(encoding="utf-8").splitlines() if "container_name:" in line)      # the name it has on an edge, not on a gateway
SCRIPT = ROOT / "scripts" / "pki" / "renew-step-identities.sh"
sys.path.insert(0, str(ROOT / "scripts"))
import step_ca  # noqa: E402

PEM = serialization.Encoding.PEM


def named(name):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])


class CA:
    """A root and what it signs."""

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.root = self.sign(named("root"), self.key.public_key(), (-60, 60))

    def sign(self, subject, public, days):
        start, end = (datetime.now(timezone.utc) + timedelta(days=day) for day in days)
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(named("root")).public_key(public).serial_number(x509.random_serial_number())
                .not_valid_before(start).not_valid_after(end).add_extension(x509.BasicConstraints(subject == named("root"), None), True).sign(self.key, hashes.SHA256()))


class Join:
    """The service: what it was sent, and what it answers."""

    def __init__(self, ca):
        self.requests, self.ca, self.name, self.as_json, self.code, self.text = [], ca, None, False, 200, None
        rig = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                rig.requests.append((self.path, body))
                csr = x509.load_pem_x509_csr(body)
                text = rig.text or rig.ca.sign(named(rig.name) if rig.name else csr.subject, csr.public_key(), (0, 30)).public_bytes(PEM).decode()
                answer = (json.dumps({"chain": text, "root": "x"}) if rig.as_json else text).encode()
                self.send_response(rig.code)
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class Router:
    """Its files, with a certificate that has less than a third of its life left."""

    def __init__(self, folder):
        self.ca, self.folder = CA(), folder
        self.root, self.cert, self.key = (folder / name for name in ("efdi-ca-root.pem", "a-edge-cert.pem", "a-edge-key.pem"))
        self.root.write_bytes(self.ca.root.public_bytes(PEM))
        self.make((-25, 5))

    def make(self, days):
        key = ec.generate_private_key(ec.SECP256R1())
        self.cert.write_bytes(self.ca.sign(named("a-edge"), key.public_key(), days).public_bytes(PEM))
        self.key.write_bytes(key.private_bytes(PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))

    def files(self):
        return self.cert.read_bytes(), self.key.read_bytes()

    def renew(self, *urls):
        return step_ca.renew_at(list(urls), self.root, self.cert, self.key)

    def well(self):
        step_ca.check(self.root, self.cert, self.key, "a-edge")
        return [p.name for p in self.folder.iterdir() if p.suffix in (".new", ".next")] == []


@pytest.fixture
def router(tmp_path):
    return Router(tmp_path)


@pytest.fixture
def join(router):
    made = Join(router.ca)
    yield made
    made.server.shutdown()


@pytest.mark.parametrize("as_json", [False, True])
def test_a_new_key_and_certificate_come_when_a_third_is_left(router, join, as_json):
    join.as_json, before = as_json, router.files()
    assert router.renew("http://127.0.0.1:9", join.url) is True      # the first address does not answer
    assert router.well() and router.cert.read_bytes() != before[0] and router.key.read_bytes() != before[1]
    (path, body), = join.requests
    csr = x509.load_pem_x509_csr(body)
    assert path == "/certificate" and csr.subject == named("a-edge") and len(csr.extensions) == 0      # efdi-join takes the name and nothing else
    if os.name == "posix":
        assert router.key.stat().st_mode & 0o777 == 0o600
    assert router.renew(join.url) is False and len(join.requests) == 1      # fresh now


def test_a_certificate_that_ended_is_replaced_too(router, join):
    """A router that was off for a month: a CA would renew it no more."""
    router.make((-40, -5))
    assert router.renew(join.url) is True and router.well()


@pytest.mark.parametrize("wrong", [{"code": 403, "text": "a-edge is not let in.\n"}, {"code": 429, "text": "wait\n"}, {"name": "b-edge"}, {"ca": CA()}, {"text": "<html>"}, {"text": "[1]"}])
def test_the_old_ones_stay_when_no_answer_is_good_and_the_next_address_is_asked(router, join, wrong):
    before, good = router.files(), Join(router.ca)
    vars(join).update(wrong)
    with pytest.raises(ValueError):
        router.renew(join.url)
    assert router.files() == before and router.well()
    assert router.renew(join.url, good.url) is True and router.well() and router.files() != before
    good.server.shutdown()


def test_a_stop_between_the_two_files_is_repaired_at_the_next_look(router, join, monkeypatch):
    replace = os.replace

    def stops(old, new):
        if Path(new) == router.cert:
            raise KeyboardInterrupt
        replace(old, new)
    monkeypatch.setattr(step_ca.os, "replace", stops)
    with pytest.raises(KeyboardInterrupt):
        router.renew(join.url)
    monkeypatch.setattr(step_ca.os, "replace", replace)
    with pytest.raises(ValueError):
        step_ca.check(router.root, router.cert, router.key, "a-edge")
    assert router.renew("http://127.0.0.1:9") is True and router.well()      # without asking anybody


def script(router, tmp_path, urls, **env):
    """The service cert-renewer, once, with a stand-in for docker."""
    (tmp_path / "bin").mkdir(exist_ok=True)
    (tmp_path / "bin/docker").write_text(f'#!/bin/sh\necho "$*" >> {tmp_path}/calls\n[ -z "${{NO_RESTART:-}}" ]\n')
    (tmp_path / "bin/docker").chmod(0o755)
    full = {**os.environ, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "EFDI_RENEW_URLS": urls, "EFDI_RENEW_PYTHON": sys.executable,
            "EFDI_STEP_RENEW_RUNTIME_CERT_PATH": str(tmp_path / "tls/router-cert.pem"), "EFDI_STEP_RENEW_RUNTIME_KEY_PATH": str(tmp_path / "tls/router-key.pem"), **env}
    done = subprocess.run(["bash", str(SCRIPT), "", str(router.root), f"{router.cert}:{router.key}"], env=full, capture_output=True, text=True, timeout=60)
    calls = tmp_path / "calls"
    return done, calls.read_text() if calls.exists() else ""


@pytest.fixture
def in_use(router, tmp_path):
    """The router's own copies, as scripts/install.sh makes them. -> are they the ones of now?"""
    (tmp_path / "tls").mkdir()
    for source, name, mode in ((router.cert, "router-cert.pem", 0o644), (router.key, "router-key.pem", 0o640)):
        (tmp_path / "tls" / name).write_bytes(source.read_bytes())
        (tmp_path / "tls" / name).chmod(mode)
    return lambda: ((tmp_path / "tls/router-cert.pem").read_bytes(), (tmp_path / "tls/router-key.pem").read_bytes()) == router.files()


posix = pytest.mark.skipif(os.name != "posix", reason="bash")


@posix
def test_the_router_gets_both_files_and_starts_again(router, join, tmp_path, in_use):
    before = router.files()
    done, calls = script(router, tmp_path, f"http://127.0.0.1:9 {join.url}")
    assert done.returncode == 0, done.stderr
    assert router.files() != before and in_use() and calls.splitlines()[0] == f"restart {ROUTER}"
    assert (tmp_path / "tls/router-key.pem").stat().st_mode & 0o777 == 0o640      # the router reads it as its group
    done, again = script(router, tmp_path, join.url)
    assert done.returncode == 0 and again == calls and len(join.requests) == 1      # nothing to do


@posix
def test_a_router_that_is_not_let_in_keeps_running(router, join, tmp_path, in_use):
    join.code, before = 403, router.files()
    done, calls = script(router, tmp_path, join.url)
    assert done.returncode != 0 and router.files() == before and in_use() and calls == "" and "403" in done.stderr + done.stdout


@posix
def test_a_renewal_that_did_not_reach_the_router_is_loaded_later(router, join, tmp_path, in_use):
    """The machine lost power, or docker failed, after the new files were there."""
    assert router.renew(join.url) is True and not in_use()
    assert script(router, tmp_path, join.url, NO_RESTART="1")[0].returncode != 0
    done, calls = script(router, tmp_path, join.url)
    assert done.returncode == 0 and in_use() and calls.count(f"restart {ROUTER}") == 2, done.stderr


@posix
@pytest.mark.parametrize("setting", ["EFDI_RENEW_URLS=http://192.0.2.2:8000 http://192.0.2.3:8000", "EFDI_STEP_CA_URL=https://ca:9000", "EFDI_STEP_CA_URL="])
def test_the_service_runs_with_one_of_the_two_settings(router, tmp_path, setting):
    """start.sh as supervisor.py asks it; the setting has a space in it."""
    repo = tmp_path / "repo"
    shutil.copytree(ROOT / "scripts", repo / "scripts")
    (repo / "compose/venv/bin").mkdir(parents=True)
    (repo / "compose/venv/bin/python3").symlink_to(sys.executable)
    (repo / "compose/.env").write_text(f"EDGE_MODE=gateway\nPARTNER_NAMESPACE=a-edge\nPOD_STATE_DIR={tmp_path}\nEFDI_CERT_DIR={router.folder}\n{setting}\n")
    done = subprocess.run(["bash", str(repo / "scripts/start.sh"), "--check-all"], capture_output=True, text=True, timeout=60)
    assert "presence\tready" in done.stdout, done.stderr
    assert ("cert-renewer\tready" in done.stdout) is (not setting.endswith("="))


def test_edge_py_asks_there_and_without_the_setting_the_ca(router, monkeypatch):
    import edge
    asked = []
    monkeypatch.setattr(step_ca, "renew_at", lambda urls, *files: asked.append(("join", urls)) or True)
    monkeypatch.setattr(step_ca, "renew", lambda urls, *files: asked.append(("ca", urls)) or True)
    found = {"EFDI_CERT_DIR": str(router.folder), "PARTNER_NAMESPACE": "a-edge", "EFDI_STEP_CA_URL": "https://ca:9000"}
    assert edge.renewed(found) and edge.renewed({**found, "EFDI_RENEW_URLS": "http://m2:8000 http://m3:8000"})
    assert edge.renewed({"EFDI_CERT_DIR": str(router.folder), "PARTNER_NAMESPACE": "a-edge", "EFDI_RENEW_URLS": "http://m2:8000"})
    assert asked == [("ca", ["https://ca:9000"]), ("join", ["http://m2:8000", "http://m3:8000"]), ("join", ["http://m2:8000"])]
