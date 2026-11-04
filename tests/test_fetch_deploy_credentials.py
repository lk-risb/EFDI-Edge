"""The router's credential helper: signs a fetch request with its own certificate, answers git only for the gateway's host, keeps nothing."""

import io
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "compose" / "control"))
import fetch_deploy_credentials as fdc  # noqa: E402
from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402
from signed_command import canonical  # noqa: E402


def _cert(tmp_path, ns="site-a-01-edge"):
    import datetime
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ns)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
            .not_valid_before(now - datetime.timedelta(hours=1)).not_valid_after(now + datetime.timedelta(hours=1)).sign(key, hashes.SHA256()))
    (tmp_path / f"{ns}-key.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (tmp_path / f"{ns}-cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "efdi-ca-root.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return ns, cert


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return json.dumps(self.body).encode()


def run(tmp_path, answer, host="git.example.test", env_extra=None):
    ns, _ = _cert(tmp_path)
    seen = []

    def urlopen(request, timeout):
        seen.append((request.full_url, json.loads(request.data), timeout))
        return FakeResponse(answer)
    env = {"PARTNER_NAMESPACE": ns, "EFDI_CERT_DIR": str(tmp_path), "GATEWAY_WEBUI_URL": "https://gw.example.test", **(env_extra or {})}
    out, err = io.StringIO(), io.StringIO()
    rc = fdc.main(["x", "get"], io.StringIO(f"protocol=https\nhost={host}\n\n"), out, err, env, urlopen)
    return rc, out.getvalue(), err.getvalue(), seen


GOOD = {"host": "git.example.test", "username": "efdi-deploy", "password": "tok-0123456789"}      # gitleaks:allow (a made-up test value)


def test_the_request_is_signed_with_the_routers_certificate_and_the_answer_goes_to_git(tmp_path):
    rc, out, err, seen = run(tmp_path, GOOD)
    assert rc == 0 and out == "username=efdi-deploy\npassword=tok-0123456789\n" and err == ""      # gitleaks:allow (a made-up test value)
    url, envelope, timeout = seen[0]
    assert url == "https://gw.example.test/api/deploy-credentials/fetch" and timeout == fdc.TIMEOUT_S
    assert envelope["payload"]["action"] == "fetch" and envelope["payload"]["target"] == "deploy-credentials"
    leaf = x509.load_pem_x509_certificates(envelope["chain"].encode())[0]
    import base64
    leaf.public_key().verify(base64.b64decode(envelope["signature"]), canonical(envelope["payload"]), ec.ECDSA(hashes.SHA256()))   # a real, checkable signature


def test_git_gets_nothing_for_another_host_or_when_the_gateway_has_none(tmp_path):
    assert run(tmp_path, GOOD, host="evil.example.test")[1] == ""
    assert run(tmp_path, {"host": "git.example.test"})[1] == ""


def test_failures_say_why_without_the_secret_and_plain_http_is_refused(tmp_path):
    def boom(request, timeout):
        raise OSError("connection refused")
    ns, _ = _cert(tmp_path)
    env = {"PARTNER_NAMESPACE": ns, "EFDI_CERT_DIR": str(tmp_path), "GATEWAY_WEBUI_URL": "https://gw.example.test"}
    out, err = io.StringIO(), io.StringIO()
    assert fdc.main(["x", "get"], io.StringIO("host=git.example.test\n\n"), out, err, env, boom) == 0
    assert out.getvalue() == "" and "OSError" in err.getvalue()
    rc, out, err, _ = run(tmp_path, GOOD, env_extra={"GATEWAY_WEBUI_URL": "http://gw.example.test"})
    assert out == "" and "ValueError" in err
    assert fdc.main(["x", "store"], io.StringIO(""), io.StringIO(), io.StringIO(), {}, None) == 0     # only `get` is answered
