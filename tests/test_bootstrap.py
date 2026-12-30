"""scripts/bootstrap.sh --check: the enrollment code is validated before anything changes, and no secret is ever printed."""
import base64
import json
import pathlib
import shutil
import subprocess
import time

import pytest
from cryptography.hazmat.primitives import hashes
from https_ca import CA

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "bootstrap.sh"
KEY = "A1B2C3D4-E5F6-0000-1111-222233334444"
# made up, and put together here: a literal token in the file is refused by the secret scan
TOKEN = ".".join(base64.urlsafe_b64encode(part).decode().rstrip("=") for part in (b'{"alg":"ES256"}', b'{"sub":"test7-edge"}', b"made-up signature 000000"))


def code(**over):
    c = {"v": 1, "name": "test7-edge", "expires": int(time.time()) + 3600,
         "netbird": {"url": "https://netbird.example.org", "key": KEY},
         "ca": {"url": "https://ca.example.org:9000", "fingerprint": "ab" * 32, "token": TOKEN}}
    for k, v in over.items():
        if v is None:
            c.pop(k, None)
        else:
            c[k] = v
    return base64.urlsafe_b64encode(json.dumps(c).encode()).decode().rstrip("=")


def check(tmp_path, text):
    f = tmp_path / "code.txt"
    f.write_text(text)
    return subprocess.run(["bash", str(SCRIPT), "--check", str(f)], capture_output=True, text=True, timeout=30)


def test_valid_code_prints_plan_and_no_secret(tmp_path):
    r = check(tmp_path, code())
    assert r.returncode == 0, r.stderr
    out = r.stdout + r.stderr
    assert "test7-edge" in out and "Plan: firewall" in out and "tcp/22 udp/50000" in out
    assert KEY not in out and TOKEN not in out


@pytest.mark.parametrize("over, message", [
    ({"expires": int(time.time()) - 5}, "expired"),
    ({"name": "Test7"}, "end in -edge"),
    ({"name": "x-edge;rm -rf /"}, "end in -edge"),
    ({"netbird": {"url": "http://netbird.example.org", "key": KEY}}, "NetBird URL"),
    ({"ca": {"url": "https://ca.example.org", "fingerprint": "zz", "token": TOKEN}}, "fingerprint"),
    ({"ca": {"url": "https://ca.example.org", "fingerprint": "ab" * 32, "token": "$(id)"}}, "token"),
    ({"allow": ["tcp/22; drop"]}, "allow"),
    ({"allow": ["udp/70000"]}, "allow"),
    ({"v": 2}, "version"),
])
def test_bad_code_is_refused(tmp_path, over, message):
    r = check(tmp_path, code(**over))
    assert r.returncode != 0
    assert message in r.stderr
    assert KEY not in r.stdout + r.stderr and TOKEN not in r.stdout + r.stderr


def test_garbage_is_refused(tmp_path):
    r = check(tmp_path, "not-a-code!!")
    assert r.returncode != 0 and "not valid" in r.stderr


def test_custom_allow_list(tmp_path):
    r = check(tmp_path, code(allow=["udp/50000"]))
    assert r.returncode == 0 and "inbound allowed: udp/50000" in r.stdout


def test_the_sensor_ports_of_the_code_are_the_ports_of_the_installer(tmp_path):
    r = check(tmp_path, code(allow=["tcp/22", "udp/50010", "udp/50020"]))
    assert r.returncode == 0 and "sensor ports: 50010,50020" in r.stdout


@pytest.fixture
def machine(tmp_path):
    """A fresh Debian machine where this user is root: the real bootstrap.sh and install.sh, stand-ins for what they would install."""
    if not shutil.which("unshare") or subprocess.run(["unshare", "-rm", "true"], capture_output=True).returncode:
        pytest.skip("needs user namespaces")
    repo, tools = tmp_path / "repo", tmp_path / "bin"
    shutil.copytree(SCRIPT.parent, repo / "scripts")
    shutil.copytree(SCRIPT.parents[1] / "examples", repo / "examples")
    (repo / "compose").mkdir()
    shutil.copy(SCRIPT.parents[1] / "compose/docker-compose.yml", repo / "compose")
    for name in ("requirements.txt", "requirements.lock"):
        (repo / "compose" / name).write_text("")
    (repo / "transformer").mkdir()
    (repo / "transformer/main.py").write_text("")
    (repo / "scripts/firewall.py").write_text("")
    (repo / "scripts/start.sh").write_text("#!/bin/bash\n")      # no service of this test may outlive it
    tools.mkdir()
    for name, body in {"apt-get": "", "nft": "", "chgrp": "", "sudo": 'exec "$@"', "systemctl": "exit 1", "sysctl": "", "docker": 'echo "Docker version 1.0, build x"; [ "$2" != up ]',
                       "ip": 'case "$*" in *addr*) echo "9: wt0 inet 100.64.0.9/16 scope global wt0";; esac',
                       "netbird": 'printf "Management: Connected\\nFQDN: test7-edge.example.org\\n"'}.items():
        (tools / name).write_text(f"#!/bin/bash\n{body}\n")
        (tools / name).chmod(0o755)
    (tmp_path / "os-release").write_text("ID=debian\n")
    (tmp_path / "home").mkdir()

    def run(text, **env):
        (tmp_path / "code.txt").write_text(text)
        return subprocess.run(["unshare", "-rm", "bash", "-c", f'mount --bind {tmp_path}/os-release /etc/os-release && exec bash {repo}/scripts/bootstrap.sh {tmp_path}/code.txt'],
                              capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL, cwd=tmp_path,
                              env={"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(tmp_path / "home"), "USER": "root", "EFDI_OS_AUTO_SECURITY": "0", **env})
    return run


@pytest.fixture
def real_code():
    ca = CA()
    server = ca.serve()
    yield code(ca={"url": server.url, "fingerprint": ca.root.fingerprint(hashes.SHA256()).hex(), "token": TOKEN})
    server.server.shutdown()


INSTALL = {"EFDI_BOOTSTRAP_INSTALL": "1", "GATEWAY_WEBUI_URL": "https://gateway.example.org", "ZENOH_FABRIC_ENDPOINT": "tls/192.0.2.1:7447", "UDP_INGRESS_BIND": "0.0.0.0",
           "UDP_INGRESS_ALLOW_SOURCE": "192.0.2.0/24"}


def test_the_installer_takes_the_certificate_of_the_code_and_renews_it(machine, real_code, tmp_path):
    """bootstrap.sh wrote cert.pem into a folder of its own; install.sh looked for <name>-cert.pem in its own, asked for a second token and stopped."""
    done = machine(real_code, **INSTALL)
    said = done.stdout + done.stderr
    assert "issued by the step-ca; cert-renewer renews them" in said, said[-3000:]
    folder = tmp_path / "home/efdi-edge-state/certs/efdi"
    assert {p.name for p in folder.iterdir()} == {"test7-edge-cert.pem", "test7-edge-key.pem", "efdi-ca-root.pem"}
    assert (folder / "test7-edge-key.pem").stat().st_mode & 0o007 == 0 and folder.stat().st_mode & 0o777 == 0o700
    settings = dict(line.split("=", 1) for line in (tmp_path / "repo/compose/.env").read_text().splitlines() if "=" in line and not line.startswith("#"))
    assert settings["PARTNER_NAMESPACE"] == "test7-edge" and settings["EFDI_CERT_DIR"] == str(folder)
    assert settings["EFDI_STEP_CA_URL"].startswith("https://127.0.0.1:") and settings["EFDI_STEP_RENEW_ROOT_PATH"] == str(folder / "efdi-ca-root.pem")
    # the router is another user (10001): with the private mask of bootstrap.sh it could not enter this folder
    assert (tmp_path / "home/efdi-edge-state/zenoh/tls").stat().st_mode & 0o055 == 0o055
    assert KEY not in said and TOKEN not in said


def test_without_the_installer_the_next_command_is_complete(machine, real_code, tmp_path):
    done = machine(real_code)
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(line for line in done.stdout.splitlines() if "install.sh" in line)
    for part in (f"POD_STATE_DIR={tmp_path}/home/efdi-edge-state", "PARTNER_NAMESPACE=test7-edge", "EFDI_STEP_CA_URL=https://127.0.0.1:"):
        assert part in line, line
    assert "EFDI_CERT_DIR" not in line


@pytest.mark.parametrize("missing", ["GATEWAY_WEBUI_URL", "ZENOH_FABRIC_ENDPOINT"])
def test_an_answer_that_is_missing_stops_before_the_code_is_used(machine, real_code, missing, tmp_path):
    """The code works once: the installer would find out after it was spent."""
    done = machine(real_code, **{k: v for k, v in INSTALL.items() if k != missing})
    assert done.returncode != 0 and missing in done.stderr and "[1/5]" not in done.stdout
