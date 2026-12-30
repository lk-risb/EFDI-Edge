"""scripts/pki/renew-step-identities.sh at a CA: this node's own first; one that does not answer is skipped, a refusal is final. Without a CA: test_renew_at_join.py."""
import os
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec
from https_ca import CA, PEM, named, private

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "pki" / "renew-step-identities.sh"
ROUTER = next(line.split()[-1] for line in (ROOT / "compose/docker-compose.yml").read_text(encoding="utf-8").splitlines() if "container_name:" in line)      # the name it has on an edge, not on a gateway
NOBODY = "https://127.0.0.1:9"      # no CA answers there
sys.path.insert(0, str(ROOT / "scripts"))
import step_ca  # noqa: E402

pytestmark = pytest.mark.skipif(os.name != "posix", reason="bash")


class Router:
    """An edge router's files as scripts/install.sh leaves them, and a stand-in for docker that notes its calls."""

    def __init__(self, folder, days=(-25, 5)):
        self.ca, self.folder = CA(), folder
        self.root, self.cert, self.key = (folder / name for name in ("root.pem", "cert.pem", "key.pem"))
        key = ec.generate_private_key(ec.SECP256R1())
        self.root.write_bytes(self.ca.root.public_bytes(PEM))
        self.cert.write_bytes(self.ca.sign(named("a-edge"), key.public_key(), days).public_bytes(PEM))
        self.key.write_bytes(private(key))
        self.first = self.cert.read_bytes()
        (folder / "tls").mkdir()
        self.used, self.used_key = folder / "tls/router-cert.pem", folder / "tls/router-key.pem"
        self.used.write_bytes(self.first)
        self.used_key.write_bytes(self.key.read_bytes())
        (folder / "bin").mkdir()
        (folder / "bin/docker").write_text(f'#!/bin/sh\necho "$*" >> {folder}/calls\n[ -z "${{NO_RESTART:-}}" ]\n')
        (folder / "bin/docker").chmod(0o755)

    def look(self, url, *others, umask=0o022, **env):
        """The service cert-renewer, once."""
        full = {**os.environ, "PATH": f"{self.folder / 'bin'}:{os.environ['PATH']}", "EFDI_ZENOH_MODE": "docker", "EFDI_RENEW_PYTHON": sys.executable,
                "EFDI_STEP_CA_URLS": " ".join(others), "EFDI_STEP_RENEW_RUNTIME_CERT_PATH": str(self.used), "EFDI_STEP_RENEW_RUNTIME_KEY_PATH": str(self.used_key), **env}
        full.pop("EFDI_RENEW_URLS", None)
        return subprocess.run(["bash", str(SCRIPT), url, str(self.root), f"{self.cert}:{self.key}"], env=full, capture_output=True, text=True, timeout=60, umask=umask)

    def calls(self):
        return (self.folder / "calls").read_text().splitlines() if (self.folder / "calls").exists() else []

    def renewed(self):
        """A new certificate for the same key, in use."""
        new = self.cert.read_bytes()
        return new != self.first and self.used.read_bytes() == new and x509.load_pem_x509_certificate(new).public_key() == x509.load_pem_x509_certificate(self.first).public_key() \
            and self.used_key.read_bytes() == self.key.read_bytes()

    def untouched(self):
        return self.cert.read_bytes() == self.used.read_bytes() == self.first and self.calls() == []


@pytest.fixture
def router(tmp_path):
    return Router(tmp_path)


def test_an_unreachable_own_ca_is_skipped_and_the_next_one_renews(router):
    second, third = router.ca.serve(), router.ca.serve()
    done = router.look(NOBODY, second.url, third.url)
    assert done.returncode == 0, done.stderr
    assert router.renewed() and second.asked == ["/1.0/renew"] and third.asked == []
    assert router.calls() == [f"restart {ROUTER}"]      # and no container that asks for the certificate
    assert router.look(NOBODY, second.url).returncode == 0 and len(second.asked) == 1 and len(router.calls()) == 1      # fresh now


def test_a_refusal_from_a_ca_that_answers_is_final(router):
    first, second = router.ca.serve(refuses=True), router.ca.serve()
    done = router.look(first.url, second.url)
    assert done.returncode != 0 and "refused" in done.stderr
    assert router.untouched() and first.asked and second.asked == []


def test_no_ca_answers(router):
    done = router.look(NOBODY)
    assert done.returncode != 0 and "no CA answered" in done.stderr and router.untouched()


def test_a_restart_that_failed_is_tried_again(router):
    ca = router.ca.serve()
    assert router.look(ca.url, NO_RESTART="1").returncode != 0
    assert router.look(ca.url).returncode == 0 and router.renewed()
    assert len(ca.asked) == 1 and router.calls() == [f"restart {ROUTER}"] * 2      # nothing to renew the second time, still to load
    assert router.look(ca.url).returncode == 0 and len(router.calls()) == 2


def test_a_renewal_that_did_not_reach_the_router_is_loaded_later(router):
    """The machine lost power between the new certificate and the router's copy: the router would run until the old one ends."""
    public = x509.load_pem_x509_certificate(router.first).public_key()
    router.cert.write_bytes(router.ca.sign(named("a-edge"), public, (0, 30)).public_bytes(PEM))
    assert router.look(NOBODY).returncode == 0
    assert router.renewed() and router.calls() == [f"restart {ROUTER}"]


@pytest.mark.parametrize("own, others", [("http://ca4:9000", []), (NOBODY, ["http://ca3:9000"])])
def test_every_ca_url_must_be_https(router, own, others):
    assert router.look(own, *others).returncode == 2 and router.untouched()


@pytest.mark.parametrize("days, own_limit, renews", [((-21, 9), "", True), ((-19, 11), "", False), ((-0.7, 0.3), "", True), ((-0.5, 0.5), "", False),
                                                     ((-19, 11), str(12 * 86400), True), ((-21, 9), str(8 * 86400), False)])
def test_a_certificate_is_renewed_when_a_third_of_its_life_is_left(tmp_path, days, own_limit, renews):
    """Eight hours suit a certificate of a day. One of 30 days would then have one night to find its CA: a cut of a day ends every link."""
    router = Router(tmp_path, days)
    ca = router.ca.serve()
    done = router.look(ca.url, EFDI_STEP_RENEW_BEFORE_SECONDS=own_limit)
    assert done.returncode == 0, done.stderr
    assert (router.renewed() if renews else router.untouched()) and bool(ca.asked) is renews


def test_edge_py_reads_the_own_limit_from_its_settings(router):
    """It does not put them into its environment."""
    ca = router.ca.serve()
    for own_limit, renews in ((4, False), (6, True)):      # five days are left
        found = {"EFDI_STEP_CA_URL": ca.url, "EFDI_STEP_RENEW_BEFORE_SECONDS": str(own_limit * 86400)}
        assert step_ca.renew_with(found, router.root, router.cert, router.key) is renews and bool(ca.asked) is renews


def test_everybody_can_read_the_new_certificate_and_the_owner_alone_the_key(router):
    """The router reads the certificate as another user, also when this service was started with a private umask."""
    router.key.chmod(0o600)
    assert router.look(router.ca.serve().url, umask=0o077).returncode == 0 and router.renewed()
    assert [p.stat().st_mode & 0o777 for p in (router.cert, router.used, router.key)] == [0o644, 0o644, 0o600]


def test_a_file_that_is_no_certificate_is_reported_and_restarts_nothing(router):
    router.cert.write_text("half a file\n")
    done = router.look(router.ca.serve().url)
    assert done.returncode == 1 and router.calls() == [] and "Traceback" not in done.stderr and "no certificate" in done.stderr
    assert router.used.read_bytes() == router.first      # it keeps the good one
