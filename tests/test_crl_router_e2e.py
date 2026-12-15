"""An edge router rendered the way install.sh renders it (envsubst of examples/zenoh-router.json5.tmpl), then scripts/crl_config.py with a real
CRL, run on the real image (1.10.2-pq-crl): a revoked certificate is refused, a valid one connects. Also the install-crl-fetch.sh unit for
this repo. The router test is opt-in (EFDI_E2E=1; needs docker, openssl, envsubst and the router image), about 20 seconds."""

import datetime
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
IMAGE = os.environ.get("EFDI_ZENOH_ROUTER_TAG", "efdi-zenoh-router:1.10.2-pq-crl")
EDGE_TLS, EDGE_LOCAL = 17592, 17593
E2E = os.environ.get("EFDI_E2E") == "1" and all(shutil.which(t) for t in ("docker", "openssl", "envsubst"))


def test_the_timer_restarts_only_the_edge_router_and_reads_the_edge_root(tmp_path):
    env = dict(os.environ, EFDI_CRL_MIRRORS="http://192.0.2.80", POD_STATE_DIR=str(tmp_path))
    out = subprocess.run([str(ROOT / "scripts" / "install-crl-fetch.sh"), "--print"], env=env, capture_output=True, text=True, check=True).stdout
    exec_line = next(line for line in out.splitlines() if line.startswith("ExecStart="))
    assert "'^efdi-edge-zenoh-router$$'" in exec_line                    # $$: systemd would expand a single $
    assert "%s/zenoh/tls/ca-root.pem" % tmp_path in exec_line and "%s/zenoh/tls/crl.pem" % tmp_path in exec_line
    assert "OnUnitActiveSec=1h" in out


def test_not_configured_installs_nothing(tmp_path):
    env = dict(os.environ, EFDI_CRL_MIRRORS="", POD_STATE_DIR=str(tmp_path), EFDI_SYSTEMD_DIR=str(tmp_path))
    result = subprocess.run([str(ROOT / "scripts" / "install-crl-fetch.sh")], env=env, capture_output=True, text=True)
    assert result.returncode == 0 and "not set" in result.stdout and not list(tmp_path.glob("*.service"))


def sh(*cmd, cwd):
    subprocess.run(cmd, cwd=cwd, check=True, capture_output=True)


def leaf(d, cn):
    sh("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", f"{cn}-key.pem", "-out", f"{cn}.csr", "-subj", f"/CN={cn}", cwd=d)
    pathlib.Path(d, f"{cn}.ext").write_text("subjectAltName=DNS:localhost,IP:127.0.0.1\nkeyUsage=critical,digitalSignature\n"
                                            "extendedKeyUsage=serverAuth,clientAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n")
    sh("openssl", "x509", "-req", "-in", f"{cn}.csr", "-CA", "ca.pem", "-CAkey", "ca-key.pem", "-CAcreateserial", "-out", f"{cn}.pem", "-days", "2",
       "-extfile", f"{cn}.ext", cwd=d)


def crl_revoking(d, cn) -> bytes:
    x509 = pytest.importorskip("cryptography.x509")
    from cryptography.hazmat.primitives import hashes, serialization
    ca_cert = x509.load_pem_x509_certificate((d / "ca.pem").read_bytes())
    ca_key = serialization.load_pem_private_key((d / "ca-key.pem").read_bytes(), password=None)
    revoked = x509.load_pem_x509_certificate((d / f"{cn}.pem").read_bytes())
    now = datetime.datetime.now(datetime.timezone.utc)
    b = (x509.CertificateRevocationListBuilder().issuer_name(ca_cert.subject).last_update(now).next_update(now + datetime.timedelta(days=1))
         .add_revoked_certificate(x509.RevokedCertificateBuilder().serial_number(revoked.serial_number).revocation_date(now).build())
         .add_extension(x509.CRLNumber(1), critical=False))
    return b.sign(ca_key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)


def wait_port(port, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        with socket.socket() as s:
            s.settimeout(0.3)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.3)
    return False


def connects(zenoh, d, cn) -> bool:
    conf = zenoh.Config.from_json5(
        '{mode: "client", connect: {endpoints: ["tls/127.0.0.1:%d"], timeout_ms: 4000}, scouting: {multicast: {enabled: false}},'
        ' transport: {link: {tls: {root_ca_certificate: "%s/ca.pem", connect_certificate: "%s/%s.pem", connect_private_key: "%s/%s-key.pem",'
        ' enable_mtls: true, verify_name_on_connect: false}}}}' % (EDGE_TLS, d, d, cn, d, cn))
    try:
        zenoh.open(conf).close()
        return True
    except zenoh.ZError:
        return False


@pytest.mark.skipif(not E2E, reason="opt-in: EFDI_E2E=1, docker, openssl, envsubst, the router image")
def test_a_revoked_certificate_is_refused_and_a_valid_one_connects():
    zenoh = pytest.importorskip("zenoh")
    d = pathlib.Path(tempfile.mkdtemp(prefix="efdi-edge-crl-e2e-"))
    name = f"e2e-crl-edge-{os.getpid()}"
    try:
        sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca-key.pem", "-out", "ca.pem", "-days", "2", "-subj", "/CN=ca",
           "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-addext", "subjectKeyIdentifier=hash", cwd=d)
        for cn in ("test-edge", "gateway1", "stolen-gateway"):
            leaf(d, cn)
        tls = d / "zenoh" / "tls"
        tls.mkdir(parents=True)
        for src, dst in (("test-edge.pem", "router-cert.pem"), ("test-edge-key.pem", "router-key.pem"), ("ca.pem", "ca-root.pem")):
            shutil.copy(d / src, tls / dst)
        env = dict(os.environ, ZENOH_LISTEN_PORT=str(EDGE_TLS), ZENOH_LOCAL_TCP_PORT=str(EDGE_LOCAL), ZENOH_CONNECT_ENDPOINTS="[]",
                   PARTNER_NAMESPACE="test-edge", INBOUND_NAMESPACE="xx/org/test-edge", NAMESPACE_PREFIX="xx/org", NAMESPACE_ROOT="xx",
                   DATA_TOPIC_ROOT="xx/org/test-edge", POD_STATE_DIR=str(d), LISTEN_CERT_PEM="/etc/zenoh/tls/router-cert.pem",
                   LISTEN_KEY_PEM="/etc/zenoh/tls/router-key.pem", CONNECT_CERT_PEM="/etc/zenoh/tls/router-cert.pem",
                   CONNECT_KEY_PEM="/etc/zenoh/tls/router-key.pem", CA_ROOTS_PEM="/etc/zenoh/tls/ca-root.pem",
                   ZENOH_VERIFY_NAME_ON_CONNECT="false", ZENOH_PLUGINS_LOADING_ENABLED="false")
        config = d / "zenoh" / "config.json5"
        config.write_text(subprocess.run(["envsubst"], input=(ROOT / "examples" / "zenoh-router.json5.tmpl").read_text(), env=env,
                                         capture_output=True, text=True, check=True).stdout)
        (tls / "crl.pem").write_bytes(crl_revoking(d, "stolen-gateway"))
        patched = subprocess.run([sys.executable, str(ROOT / "scripts" / "crl_config.py"), str(config)], capture_output=True, text=True)
        assert patched.returncode == 10, patched.stdout + patched.stderr
        assert 'revocation_list: "/etc/zenoh/tls/crl.pem",' in config.read_text()
        for f in d.rglob("*"):
            f.chmod(0o755 if f.is_dir() else 0o644)      # the image runs zenohd as 10001
        subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--network", "host", "-v", f"{config}:/etc/zenoh/config.json5:ro",
                        "-v", f"{tls}:/etc/zenoh/tls:ro", IMAGE, "-c", "/etc/zenoh/config.json5"], check=True, capture_output=True)
        assert wait_port(EDGE_TLS) and wait_port(EDGE_LOCAL), subprocess.run(["docker", "logs", name], capture_output=True, text=True).stderr[-800:]
        assert connects(zenoh, d, "gateway1")
        assert not connects(zenoh, d, "stolen-gateway")
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        shutil.rmtree(d, ignore_errors=True)
