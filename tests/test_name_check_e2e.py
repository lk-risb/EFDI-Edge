"""The edge router checks the upstream certificate's name (verify_name_on_connect: true, no switch): rendered the way
install.sh renders it and run on the real router image against a stand-in gateway router. A gateway certificate that names the address
dialled is accepted; one from the same root that names something else is refused. Opt-in (EFDI_E2E=1; docker, openssl, envsubst, the image)."""

import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import time

import pytest

from test_crl_router_e2e import E2E, IMAGE, ROOT, leaf, sh, wait_port

EDGE_TLS, EDGE_LOCAL, GW_TLS, GW_LOCAL = 17602, 17603, 17604, 17605


def gateway_leaf(d, cn, san):
    sh("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", f"{cn}-key.pem", "-out", f"{cn}.csr", "-subj", f"/CN={cn}", cwd=d)
    pathlib.Path(d, f"{cn}.ext").write_text(f"subjectAltName={san}\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth,clientAuth\n"
                                            "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n")
    sh("openssl", "x509", "-req", "-in", f"{cn}.csr", "-CA", "ca.pem", "-CAkey", "ca-key.pem", "-CAcreateserial", "-out", f"{cn}.pem", "-days", "2",
       "-extfile", f"{cn}.ext", cwd=d)


def run_gateway(d, name, cn):
    conf = {"mode": "router", "listen": {"endpoints": [f"tls/127.0.0.1:{GW_TLS}", f"tcp/127.0.0.1:{GW_LOCAL}"]},
            "scouting": {"multicast": {"enabled": False}}, "adminspace": {"enabled": True, "permissions": {"read": True, "write": False}},
            "transport": {"link": {"tls": {"root_ca_certificate": "/g/ca.pem", "listen_certificate": f"/g/{cn}.pem",
                                           "listen_private_key": f"/g/{cn}-key.pem", "enable_mtls": True}}}}
    (d / "gw.json5").write_text(json.dumps(conf))
    (d / "gw.json5").chmod(0o644)
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--network", "host", "-v", f"{d}:/g:ro", IMAGE, "-c", "/g/gw.json5"],
                   check=True, capture_output=True)
    assert wait_port(GW_LOCAL), subprocess.run(["docker", "logs", name], capture_output=True, text=True).stderr[-800:]


def edge_linked(zenoh, seconds=20) -> bool:
    """True once the stand-in gateway router has a router session (the edge's link)."""
    conf = zenoh.Config.from_json5('{mode: "client", connect: {endpoints: ["tcp/127.0.0.1:%d"]}, scouting: {multicast: {enabled: false}}}' % GW_LOCAL)
    session = zenoh.open(conf)
    try:
        end = time.time() + seconds
        while time.time() < end:
            for reply in session.get("@/*/router"):
                if reply.ok and any(s.get("whatami") == "router" for s in json.loads(reply.ok.payload.to_bytes()).get("sessions", [])):
                    return True
            time.sleep(1)
        return False
    finally:
        session.close()


@pytest.mark.skipif(not E2E, reason="opt-in: EFDI_E2E=1, docker, openssl, envsubst, the router image")
def test_the_edge_accepts_only_an_upstream_certificate_that_names_the_address_dialled():
    zenoh = pytest.importorskip("zenoh")
    d = pathlib.Path(tempfile.mkdtemp(prefix="efdi-edge-name-e2e-"))
    edge, gw = f"e2e-name-edge-{os.getpid()}", f"e2e-name-gw-{os.getpid()}"
    try:
        sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca-key.pem", "-out", "ca.pem", "-days", "2", "-subj", "/CN=ca",
           "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-addext", "subjectKeyIdentifier=hash", cwd=d)
        leaf(d, "test-edge")
        gateway_leaf(d, "gateway1", "IP:127.0.0.1")                   # names the address the edge dials
        gateway_leaf(d, "impostor", "DNS:gateway.example.org")        # same root, another name (a stolen certificate, say)
        tls = d / "zenoh" / "tls"
        tls.mkdir(parents=True)
        for src, dst in (("test-edge.pem", "router-cert.pem"), ("test-edge-key.pem", "router-key.pem"), ("ca.pem", "ca-root.pem")):
            shutil.copy(d / src, tls / dst)
        env = dict(os.environ, ZENOH_LISTEN_PORT=str(EDGE_TLS), ZENOH_LOCAL_TCP_PORT=str(EDGE_LOCAL),
                   ZENOH_CONNECT_ENDPOINTS=f'["tls/127.0.0.1:{GW_TLS}"]', PARTNER_NAMESPACE="test-edge", INBOUND_NAMESPACE="xx/org/test-edge",
                   NAMESPACE_PREFIX="xx/org", NAMESPACE_ROOT="xx", DATA_TOPIC_ROOT="xx/org/test-edge", POD_STATE_DIR=str(d),
                   LISTEN_CERT_PEM="/etc/zenoh/tls/router-cert.pem", LISTEN_KEY_PEM="/etc/zenoh/tls/router-key.pem",
                   CONNECT_CERT_PEM="/etc/zenoh/tls/router-cert.pem", CONNECT_KEY_PEM="/etc/zenoh/tls/router-key.pem",
                   CA_ROOTS_PEM="/etc/zenoh/tls/ca-root.pem", ZENOH_PLUGINS_LOADING_ENABLED="false")
        config = d / "zenoh" / "config.json5"
        config.write_text(subprocess.run(["envsubst"], input=(ROOT / "examples" / "zenoh-router.json5.tmpl").read_text(), env=env,
                                         capture_output=True, text=True, check=True).stdout)
        assert "verify_name_on_connect: true" in config.read_text()
        d.chmod(0o755)
        for f in d.rglob("*"):
            f.chmod(0o755 if f.is_dir() else 0o644)      # the image runs zenohd as 10001
        for cn, expected in (("impostor", False), ("gateway1", True)):
            run_gateway(d, gw, cn)
            subprocess.run(["docker", "rm", "-f", edge], capture_output=True)
            subprocess.run(["docker", "run", "-d", "--rm", "--name", edge, "--network", "host", "-v", f"{config}:/etc/zenoh/config.json5:ro",
                            "-v", f"{tls}:/etc/zenoh/tls:ro", IMAGE, "-c", "/etc/zenoh/config.json5"], check=True, capture_output=True)
            assert wait_port(EDGE_LOCAL)
            assert edge_linked(zenoh, seconds=20 if expected else 12) is expected, cn
            subprocess.run(["docker", "rm", "-f", gw], capture_output=True)
    finally:
        subprocess.run(["docker", "rm", "-f", edge, gw], capture_output=True)
        shutil.rmtree(d, ignore_errors=True)
