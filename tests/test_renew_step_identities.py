"""scripts/pki/renew-step-identities.sh: several node CAs, own first; a CA that does not answer is skipped, a refusal is final."""
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "pki" / "renew-step-identities.sh"
ROUTER = next(line.split()[-1] for line in (ROOT / "compose/docker-compose.yml").read_text(encoding="utf-8").splitlines() if "container_name:" in line)      # the name it has on an edge, not on a gateway

# A stand-in for `docker`: `run ... step ca health --ca-url U` answers per DEAD; `ca renew --ca-url U` refuses per REFUSE, otherwise
# writes a new certificate into the host directory mounted at /work/certs. Every call is logged.
FAKE_DOCKER = r'''
import os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(" ".join(args) + "\n")
if args[0] != "run":
    sys.exit(1 if os.environ.get("NO_RESTART") else 0)
url = args[args.index("--ca-url") + 1]
if "health" in args:
    sys.exit(1 if url in os.environ.get("DEAD", "").split() else 0)
if url in os.environ.get("REFUSE", "").split():
    print("certificate has been revoked", file=sys.stderr)
    sys.exit(1)
mounts = dict(reversed(a.split(":")[:2]) for a in args if a.count(":") >= 1 and a.startswith("/") and ":/work/" in a)
cert = [a for a in args if a.startswith("/work/certs/")][0]
with open(os.path.join(mounts["/work/certs"], os.path.basename(cert)), "w") as f:
    f.write("renewed by " + url + "\n")
with open(os.path.join(mounts["/work/certs"], "wrote"), "w") as f:
    f.write(os.path.basename(cert))
'''


def rig(tmp_path, **env):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "docker").write_text(f"#!{sys.executable}\n" + FAKE_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    if "KEEP" not in env:
        _certificate(tmp_path, (0, 1))
    (tmp_path / "root.pem").write_text((tmp_path / "cert.pem").read_text())
    log = tmp_path / "calls"
    full = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_LOG=str(log), EFDI_STEP_RENEW_BEFORE_SECONDS="172800",
                EFDI_STEP_CA_URLS="https://ca3:9000 https://ca2:9000")
    full.update(env)
    result = subprocess.run(["bash", str(SCRIPT), "https://ca4:9000", str(tmp_path / "root.pem"),
                             f"{tmp_path / 'cert.pem'}:{tmp_path / 'key.pem'}"], env=full, capture_output=True, text=True)
    return result, log.read_text() if log.exists() else ""


def test_an_unreachable_own_ca_is_skipped_and_the_next_one_renews(tmp_path):
    result, calls = rig(tmp_path, DEAD="https://ca4:9000")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "cert.pem").read_text() == "renewed by https://ca3:9000\n"
    assert f"restart {ROUTER}" in calls and "https://ca2:9000" not in calls


def test_a_refusal_from_a_ca_that_answers_is_final(tmp_path):
    result, calls = rig(tmp_path, REFUSE="https://ca4:9000")
    assert result.returncode != 0
    assert "https://ca3:9000" not in calls and "restart" not in calls


def test_a_refused_pair_does_not_keep_the_other_ones_new_certificate_from_being_loaded(tmp_path):
    """The swarm renewer has two pairs: the first was renewed, the second refused, and the router kept the old first one until it ran out."""
    rig(tmp_path, REFUSE="https://ca4:9000")      # makes the files, renews nothing
    (tmp_path / "second.pem").write_text((tmp_path / "cert.pem").read_text())
    bad = (tmp_path / "bin" / "docker").read_text().replace('if url in os.environ', 'if "/work/certs/second.pem" in args or url in os.environ')
    (tmp_path / "bin" / "docker").write_text(bad)
    script_env = dict(os.environ, PATH=f"{tmp_path / 'bin'}:{os.environ['PATH']}", FAKE_LOG=str(tmp_path / "calls"), EFDI_STEP_RENEW_BEFORE_SECONDS="172800")
    pairs = [f"{tmp_path / name}:{tmp_path / 'key.pem'}" for name in ("cert.pem", "second.pem")]
    result = subprocess.run(["bash", str(SCRIPT), "https://ca4:9000", str(tmp_path / "root.pem"), *pairs], env=script_env, capture_output=True, text=True)
    assert result.returncode != 0 and (tmp_path / "cert.pem").read_text().startswith("renewed by")
    assert f"restart {ROUTER}" in (tmp_path / "calls").read_text() and not list(tmp_path.glob("*.needs-restart"))


def test_a_restart_that_failed_is_tried_again(tmp_path):
    result, _ = rig(tmp_path, NO_RESTART="1")
    assert result.returncode != 0 and (tmp_path / "cert.pem.needs-restart").exists()
    result, calls = rig(tmp_path)                                                           # a fresh certificate now: nothing to renew, still to load
    assert result.returncode == 0 and not (tmp_path / "cert.pem.needs-restart").exists()
    assert calls.count(f"restart {ROUTER}") == 2


def test_every_ca_url_must_be_https(tmp_path):
    result, _ = rig(tmp_path, EFDI_STEP_CA_URLS="http://ca3:9000")
    assert result.returncode == 2


def _certificate(folder, days):
    key, name = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "gateway4")])
    start, end = (datetime.now(timezone.utc) + timedelta(days=day) for day in days)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(start).not_valid_after(end).sign(key, hashes.SHA256()))
    (folder / "cert.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    (folder / "key.pem").write_text("k")


@pytest.mark.parametrize("before, after, renews", [(-21, 9, True), (-19, 11, False), (-0.7, 0.3, True), (-0.5, 0.5, False)])
def test_a_certificate_is_renewed_when_a_third_of_its_life_is_left(tmp_path, before, after, renews):
    """Eight hours suit a certificate of a day. One of 30 days would then have one night to find its CA: a cut of a day ends every link."""
    _certificate(tmp_path, (before, after))
    result, calls = rig(tmp_path, EFDI_STEP_RENEW_BEFORE_SECONDS="", KEEP="1")
    assert result.returncode == 0, result.stderr
    assert ("ca renew" in calls) is renews


def test_a_certificate_the_console_wrote_can_be_renewed(tmp_path):
    """The console's container (10001) owns both files: the key is read as its group, and the certificate is replaced, not written into."""
    result, calls = rig(tmp_path)
    renew = next(line for line in calls.splitlines() if " ca renew " in line)
    assert result.returncode == 0 and "--group-add 10001" in renew
    assert (tmp_path / "wrote").read_text() != "cert.pem" and (tmp_path / "cert.pem").read_text().startswith("renewed by")
    assert not [p for p in tmp_path.iterdir() if ".new" in p.name]


def test_a_machine_whose_date_command_cannot_read_a_date_renews_no_earlier(tmp_path):
    """Busybox and macOS refuse the date form of openssl: with no answer every pass would renew and restart the router."""
    _certificate(tmp_path, (-1, 29))
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "date").write_text("#!/bin/sh\necho 'date: invalid date' >&2\nexit 1\n")
    (tmp_path / "bin" / "date").chmod(0o755)
    result, calls = rig(tmp_path, EFDI_STEP_RENEW_BEFORE_SECONDS="", KEEP="1")
    assert result.returncode == 0 and calls == "", result.stderr


def test_the_time_stamps_of_the_services_do_not_reach_the_number(tmp_path):
    """start.sh puts compose/ on the Python path: every line that Python prints then starts with the time. Read as a number, that renewed at every pass."""
    _certificate(tmp_path, (-1, 29))
    result, calls = rig(tmp_path, EFDI_STEP_RENEW_BEFORE_SECONDS="", KEEP="1", PYTHONPATH=str(ROOT / "compose"))
    assert result.returncode == 0 and calls == "", result.stderr


@pytest.mark.parametrize("answer", ["", "2026-12-23T12:49:42+0000 864000"])
def test_an_answer_that_is_no_number_is_reported_and_restarts_nothing(tmp_path, answer):
    _certificate(tmp_path, (-1, 29))
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "python3").write_text(f"#!/bin/sh\necho '{answer}'\n")
    (tmp_path / "bin" / "python3").chmod(0o755)
    result, calls = rig(tmp_path, EFDI_STEP_RENEW_BEFORE_SECONDS="", KEEP="1")
    assert result.returncode == 1 and calls == "" and "cannot read the dates" in result.stderr


def test_a_file_that_is_no_certificate_is_reported_and_restarts_nothing(tmp_path):
    _certificate(tmp_path, (-1, 29))
    (tmp_path / "cert.pem").write_text("half a file\n")
    result, calls = rig(tmp_path, EFDI_STEP_RENEW_BEFORE_SECONDS="", KEEP="1")
    assert result.returncode == 1 and calls == "" and "cannot read the dates" in result.stderr
