"""edge_control: every command gets an answer, restarts run without a terminal, status carries the facts the gateway needs."""

import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "compose" / "control"))
import edge_control as ec  # noqa: E402


def test_restart_runs_the_scripts_without_a_terminal_and_restores_the_remembered_selection(monkeypatch):
    calls = []
    monkeypatch.setattr(ec, "run_script", lambda *a: calls.append(a) or (True, "ok"))
    record = ec.execute({"action": "restart", "args": {"service": "edge-udp-ingress"}})
    assert record["ok"] and calls == [("stop.sh", "edge-udp-ingress"), ("start.sh", "--restore")]


def test_restart_refuses_services_that_must_not_be_restarted_this_way(monkeypatch):
    monkeypatch.setattr(ec, "run_script", lambda *a: (_ for _ in ()).throw(AssertionError("must not run")))
    for service in ("zenoh", "edge-control", "../x", None):
        assert not ec.execute({"action": "restart", "args": {"service": service}})["ok"]
    assert not ec.execute({"action": "reboot"})["ok"]


def test_a_hanging_or_missing_script_is_an_answer_not_an_exception(monkeypatch):
    def hang(*a, **k):
        raise subprocess.TimeoutExpired("start.sh", 120)
    monkeypatch.setattr(subprocess, "run", hang)
    ok, text = ec.run_script("start.sh", "--restore")
    assert not ok and "TimeoutExpired" in text
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("no script")))
    assert ec.run_script("x.sh")[0] is False


def test_script_environment_is_non_interactive(monkeypatch):
    seen = {}
    def fake(cmd, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(subprocess, "run", fake)
    ec.run_script("start.sh", "--restore")
    assert seen["env"]["EFDI_NONINTERACTIVE"] == "1" and seen["stdin"] == subprocess.DEVNULL


def test_handle_answers_even_when_the_action_crashes(monkeypatch):
    monkeypatch.setattr(ec, "verify", lambda *a, **k: {"action": "status", "counter": 5})
    monkeypatch.setattr(ec, "write_counter", lambda v: None)
    monkeypatch.setattr(ec, "execute", lambda p: (_ for _ in ()).throw(RuntimeError("boom")))
    record = ec.handle(b"{}", b"root")
    assert record["ok"] is False and "RuntimeError" in record["error"] and record["counter"] == 5


def test_status_has_running_services_and_facts(monkeypatch, tmp_path):
    monkeypatch.setattr(ec, "STATE", str(tmp_path))
    monkeypatch.setattr(ec, "PID_DIR", str(tmp_path / ".pids"))
    record = ec.execute({"action": "status"})
    assert record["ok"] and record["running"] == [] and {"now", "version", "cert_not_after", "disk_free_mb", "edge_translate"} <= record.keys()


def test_config_changes_only_allowed_keys_and_keeps_a_backup(tmp_path):
    env = tmp_path / ".env"
    env.write_text("PARTNER_NAMESPACE=x\n#EDGE_BUFFER_SAMPLES=0\nEDGE_TRANSLATE=0\n")
    out = ec.apply_settings({"EDGE_BUFFER_SAMPLES": 500, "EDGE_TRANSLATE": "1", "EDGE_TRANSLATE_CATEGORIES": "34, 48"}, str(env))
    assert out["ok"] and out["restart"] == ["edge-translate", "edge-udp-ingress"]
    assert env.read_text().splitlines() == ["PARTNER_NAMESPACE=x", "EDGE_BUFFER_SAMPLES=500", "EDGE_TRANSLATE=1", "EDGE_TRANSLATE_CATEGORIES=34,48"]
    assert (tmp_path / ".env.bak-edge-control").read_text().startswith("PARTNER_NAMESPACE=x")
    assert ec.read_env(str(env)) == {"EDGE_BUFFER_SAMPLES": "500", "EDGE_TRANSLATE": "1", "EDGE_TRANSLATE_CATEGORIES": "34,48"}


def test_config_refuses_everything_when_one_setting_is_not_allowed_or_invalid(tmp_path):
    env = tmp_path / ".env"
    env.write_text("EDGE_TRANSLATE=0\n")
    for bad in ({"ZENOH_FABRIC_ENDPOINT": "tcp/evil:7447"}, {"EDGE_TRANSLATE": "2"}, {"EDGE_BUFFER_SAMPLES": "-1"}, {"EDGE_BUFFER_SAMPLES": "1e9"},
                {"EDGE_TRANSLATE_CATEGORIES": "34,999"}, {"EDGE_TRANSLATE": "1", "NETBIRD_SETUP_KEY": "x"}, {}, None):
        assert not ec.apply_settings(bad, str(env))["ok"]
    assert env.read_text() == "EDGE_TRANSLATE=0\n"          # nothing was written
    assert not (tmp_path / ".env.bak-edge-control").exists()
