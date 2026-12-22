"""scripts/pki/renew-step-identities.sh: several node CAs, own first; a CA that does not answer is skipped, a refusal is final."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "pki" / "renew-step-identities.sh"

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
'''


def rig(tmp_path, **env):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "docker").write_text(f"#!{sys.executable}\n" + FAKE_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-keyout",
                    str(tmp_path / "key.pem"), "-out", str(tmp_path / "cert.pem"), "-days", "1", "-subj", "/CN=gateway4"],
                   check=True, capture_output=True)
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
    assert "restart efdi-pod-zenoh-router" in calls and "https://ca2:9000" not in calls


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
    assert "restart efdi-pod-zenoh-router" in (tmp_path / "calls").read_text() and not list(tmp_path.glob("*.needs-restart"))


def test_a_restart_that_failed_is_tried_again(tmp_path):
    result, _ = rig(tmp_path, NO_RESTART="1")
    assert result.returncode != 0 and (tmp_path / "cert.pem.needs-restart").exists()
    result, calls = rig(tmp_path)                                                           # a fresh certificate now: nothing to renew, still to load
    assert result.returncode == 0 and not (tmp_path / "cert.pem.needs-restart").exists()
    assert calls.count("restart efdi-pod-zenoh-router") == 2


def test_every_ca_url_must_be_https(tmp_path):
    result, _ = rig(tmp_path, EFDI_STEP_CA_URLS="http://ca3:9000")
    assert result.returncode == 2
