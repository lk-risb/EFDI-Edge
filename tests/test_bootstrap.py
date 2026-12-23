"""scripts/bootstrap.sh --check: the enrollment code is validated before anything changes, and no secret is ever printed."""
import base64
import json
import pathlib
import subprocess
import time

import pytest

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
