"""The whole gateway-to-edge control path over a real Zenoh router (in process): signed command in, answer out.

A router-mode Zenoh session stands in for the router, the real edge_control.main() runs on it, and a second session plays the gateway.
This is the harness that would have caught: no answer on a failing script, a wrong restart sequence, a command refused for the wrong reason.
"""

import json
import pathlib
import socket
import sys
import threading
import time

import pytest

zenoh = pytest.importorskip("zenoh")

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control"):
    sys.path.insert(0, str(ROOT / sub))
sys.path.insert(0, str(ROOT / "tests"))

import edge_control as ec  # noqa: E402
import signed_command as sc  # noqa: E402
import test_signed_command as tsc  # noqa: E402
from test_signed_command import TARGET, key_pem, pem  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def harness(tmp_path, monkeypatch):
    monkeypatch.setattr(tsc, "NOW", time.time())          # the helper's certificates are valid around NOW: make that now, not 2027
    root, root_key = tsc.make("Root", ca=True, days=30)
    leaf, leaf_key = tsc.make("gateway1", root, root_key)
    (tmp_path / "root.pem").write_bytes(pem(root))
    port = free_port()
    config = zenoh.Config()
    config.insert_json5("mode", '"router"')
    config.insert_json5("listen/endpoints", json.dumps([f"tcp/127.0.0.1:{port}"]))
    config.insert_json5("scouting/multicast/enabled", "false")
    router = zenoh.open(config)
    import protocols.vendors.random.gateway as pg
    monkeypatch.setattr(pg, "ENDPOINT", f"tcp/127.0.0.1:{port}")
    monkeypatch.setattr(ec, "SLOT", TARGET)
    monkeypatch.setattr(ec, "STATE", str(tmp_path))
    monkeypatch.setattr(ec, "COUNTER_FILE", str(tmp_path / "counter"))
    monkeypatch.setattr(ec, "PID_DIR", str(tmp_path / "pids"))
    monkeypatch.setattr(ec, "ROOT_PATH", str(tmp_path / "root.pem"))
    monkeypatch.setattr(ec, "SIGNERS", {"gateway1"})
    monkeypatch.setattr(ec, "run_script", lambda *a: (True, "ok"))
    threading.Thread(target=ec.main, daemon=True).start()
    time.sleep(2.0)

    client_config = zenoh.Config()
    client_config.insert_json5("mode", '"client"')
    client_config.insert_json5("connect/endpoints", json.dumps([f"tcp/127.0.0.1:{port}"]))
    client = zenoh.open(client_config)
    answers = []
    client.declare_subscriber(f"{TARGET}/ctl/status", lambda sample: answers.append(json.loads(bytes(sample.payload))))
    time.sleep(0.5)

    def send(action="status", args=None, counter=None, issued_at=None, target=TARGET, wait=3.0):
        before = len(answers)
        body = {"action": action, "args": args or {}, "target": target, "issued_at": issued_at or time.time(),
                "counter": counter or int(time.time() * 1000)}
        client.put(f"{TARGET}/ctl/cmd", json.dumps(sc.sign(body, key_pem(leaf_key), pem(leaf))).encode())
        end = time.time() + wait
        while time.time() < end and len(answers) == before:
            time.sleep(0.1)
        return answers[-1] if len(answers) > before else None

    yield send
    client.close()
    router.close()


def test_status_comes_back_with_the_facts(harness):
    answer = harness("status")
    assert answer and answer["ok"] and answer["action"] == "status" and "version" in answer and "now" in answer


def test_restart_of_an_allowed_service_runs_and_is_answered(harness):
    answer = harness("restart", {"service": "presence"})
    assert answer and answer["ok"] and answer["service"] == "presence"


def test_refusals_are_answered_not_silent(harness):
    assert "stale" in harness("status", issued_at=time.time() - 3600)["refused"]
    assert "another router" in harness("status", target="LTU/OTHER")["refused"]
    counter = int(time.time() * 1000) + 10
    assert harness("status", counter=counter)["ok"]
    assert "already used" in harness("status", counter=counter)["refused"]


def test_a_service_that_must_not_be_restarted_is_refused_with_an_answer(harness):
    answer = harness("restart", {"service": "edge-control"})
    assert answer and answer["ok"] is False and "not restartable" in answer["error"]


def test_a_failing_script_still_gets_an_answer(harness, monkeypatch):
    monkeypatch.setattr(ec, "run_script", lambda *a: (False, "TimeoutExpired: start.sh"))
    answer = harness("restart", {"service": "presence"})
    assert answer and answer["ok"] is False and "TimeoutExpired" in answer["output"]
