"""edge_control: every command gets an answer, restarts run without a terminal, status carries the facts the gateway needs."""

import json
import pathlib
import subprocess
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "compose" / "control"))
import edge_control as ec  # noqa: E402

ORIGINAL_POPEN = subprocess.Popen


@pytest.fixture(autouse=True)
def _never_touch_the_real_host(monkeypatch):
    """These tests run on a developer machine: nothing here may reboot it or run the real stop/start/update scripts.
    A test that needs either replaces it with its own stub (a later monkeypatch wins)."""
    real_popen = subprocess.Popen

    def guarded_popen(argv, *a, **k):          # subprocess.run uses Popen too, so only refuse the reboot command itself
        if "reboot" in str(argv):
            raise AssertionError("a test tried to run a real reboot: stub subprocess.Popen in the test")
        return real_popen(argv, *a, **k)
    real_run = subprocess.run

    def guarded_run(argv, *a, **k):
        if isinstance(argv, (list, tuple)) and argv and str(argv[0]).endswith(("update.sh", "stop.sh", "start.sh")):
            raise AssertionError("a test tried to run a real host script: stub subprocess.run in the test")
        return real_run(argv, *a, **k)
    monkeypatch.setattr(ec.subprocess, "Popen", guarded_popen)
    monkeypatch.setattr(ec.subprocess, "run", guarded_run)


def test_restart_runs_the_scripts_without_a_terminal_and_restores_the_remembered_selection(monkeypatch):
    calls = []
    monkeypatch.setattr(ec, "run_script", lambda *a: calls.append(a) or (True, "ok"))
    record = ec.execute({"action": "restart", "args": {"service": "edge-udp-ingress"}})
    assert record["ok"] and calls == [("stop.sh", "edge-udp-ingress"), ("start.sh", "--restore")]


def test_restart_refuses_services_that_must_not_be_restarted_this_way(monkeypatch):
    monkeypatch.setattr(ec, "run_script", lambda *a: (_ for _ in ()).throw(AssertionError("must not run")))
    for service in ("zenoh", "edge-control", "../x", None):
        assert not ec.execute({"action": "restart", "args": {"service": service}})["ok"]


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
    assert record["ok"] and record["running"] == [] and {"now", "version", "cert_not_after", "disk_free_mb", "edge_translate", "uptime_s", "pod_uptime_s", "last_update", "deploy_history", "intent", "clock", "traffic"} <= record.keys()
    assert set(record["clock"]) == {"ok", "last_known", "behind_s"}


def test_config_changes_only_allowed_keys_and_keeps_a_backup(tmp_path):
    env = tmp_path / ".env"
    env.write_text("PARTNER_NAMESPACE=x\n#EDGE_BUFFER_SAMPLES=0\nEDGE_TRANSLATE=0\n")
    out = ec.apply_settings({"EDGE_BUFFER_SAMPLES": 500, "EDGE_TRANSLATE": "1", "EDGE_TRANSLATE_CATEGORIES": "34, 48"}, str(env))
    assert out["ok"] and out["restart"] == ["edge-translate", "edge-udp-ingress"]
    assert env.read_text().splitlines() == ["PARTNER_NAMESPACE=x", "EDGE_BUFFER_SAMPLES=500", "EDGE_TRANSLATE=1", "EDGE_TRANSLATE_CATEGORIES=34,48"]
    assert (tmp_path / ".env.bak-edge-control").read_text().startswith("PARTNER_NAMESPACE=x")
    assert ec.read_env(str(env)) == {"EDGE_BUFFER_SAMPLES": "500", "EDGE_TRANSLATE": "1", "EDGE_TRANSLATE_CATEGORIES": "34,48"}


def test_switching_translation_names_the_data_ports_too(tmp_path):
    """The data ports give CoT to the translator only when they were started with EDGE_TRANSLATE=1."""
    env = tmp_path / ".env"
    env.write_text("")
    assert ec.apply_settings({"EDGE_TRANSLATE": "1"}, str(env))["restart"] == ["edge-translate", "edge-udp-ingress"]


def test_config_accepts_any_plain_setting_but_refuses_bad_values_and_the_control_keys(tmp_path):
    env = tmp_path / ".env"
    env.write_text("EDGE_TRANSLATE=0\n")
    ok = ec.apply_settings({"ZENOH_LOG": "debug", "MY_NEW_SETTING": "a b c"}, str(env))
    assert ok["ok"] and ok["applied"] == {"ZENOH_LOG": "debug", "MY_NEW_SETTING": "a b c"}
    assert "ZENOH_LOG=debug" in env.read_text().splitlines()
    before = env.read_text()
    for bad in ({"EDGE_TRANSLATE": "2"}, {"EDGE_BUFFER_SAMPLES": "-1"}, {"EDGE_BUFFER_SAMPLES": "1e9"}, {"EDGE_TRANSLATE_CATEGORIES": "34,999"}, {"EDGE_CONTROL_SIGNERS": "evil"}, {"EDGE_MODE": "standalone"}, {"EDGE_CONTROL_ROOT": "/tmp/x"},
                {"lower": "x"}, {"OK_KEY": "line1\nINJECTED=1"}, {"OK_KEY": "x" * 501}, {"ZENOH_LOG": "debug", "EDGE_CONTROL_SIGNERS": "x"}, {}, None):
        assert not ec.apply_settings(bad, str(env))["ok"], bad
    assert env.read_text() == before                      # a refused command writes nothing


def test_exec_runs_a_command_and_always_answers():
    ok = ec.run_command({"argv": ["echo", "hello"]})
    assert ok["ok"] and ok["stdout"].strip() == "hello" and ok["rc"] == 0
    assert ec.run_command({"shell": "echo $((2+3)); exit 3"}) == {"ok": False, "rc": 3, "stdout": "5\n", "stderr": ""}
    assert not ec.run_command({"argv": ["/no/such/binary"]})["ok"]
    assert "timed out" in ec.run_command({"argv": ["sleep", "5"], "timeout_s": 1})["error"]
    for bad in ({}, {"argv": []}, {"argv": "ls"}, {"argv": ["ls"], "shell": "ls"}, {"shell": 5}, {"argv": ["ls"], "timeout_s": "x"}):
        assert not ec.run_command(bad)["ok"], bad


def test_logs_returns_the_tail_of_one_services_log(tmp_path, monkeypatch):
    monkeypatch.setattr(ec, "STATE", str(tmp_path))
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "presence.log").write_text("".join("line {}\n".format(i) for i in range(10)))
    out = ec.service_log({"service": "presence", "lines": 3})
    assert out["ok"] and out["log"] == "line 7\nline 8\nline 9\n"
    for bad in ({"service": "../../etc/passwd"}, {"service": "a b"}, {"service": "nolog"}, {}, {"service": "presence", "lines": "x"}):
        assert not ec.service_log(bad)["ok"], bad


def test_update_only_takes_a_tag_or_rollback(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(ec, "STATE", str(tmp_path))
    monkeypatch.setattr(ec, "UPDATE_LOG", str(tmp_path / "logs" / "update.log"))
    monkeypatch.setattr(ec, "UPDATE_RESULT", str(tmp_path / "last-update.json"))
    monkeypatch.setattr(ec, "LEDGER", str(tmp_path / "deploy-history.jsonl"))
    monkeypatch.setattr(ec, "git_version", lambda: "v1.0.0")
    monkeypatch.setattr(ec.subprocess, "Popen", lambda argv, **kw: calls.append((argv, kw)))
    assert ec.update({"to": "v1.2.0"})["started"] and calls[-1][0][5:] == ["--to", "v1.2.0", "--yes"]
    assert ec.update({"rollback": True})["started"] and calls[-1][0][5:] == ["--rollback", "--yes"]
    assert calls[-1][1]["start_new_session"] is True and calls[-1][1]["stdin"] is ec.subprocess.DEVNULL
    for bad in ({}, {"to": "--evil"}, {"to": "a b"}, {"to": 5}, {"to": "x;rm"}):
        assert not ec.update(bad)["ok"], bad
    assert len(calls) == 2


def test_update_runs_detached_writes_a_log_and_leaves_its_result_for_status(monkeypatch, tmp_path):
    """The update stops edge-control itself, so it must finish and record its outcome without us. A fake update.sh stands in for the real one."""
    import time
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    fake = scripts / "update.sh"
    fake.write_text("#!/bin/sh\necho updating \"$@\"\nexit 3\n")
    fake.chmod(0o755)
    monkeypatch.setattr(ec, "SCRIPTS", str(scripts))
    monkeypatch.setattr(ec, "STATE", str(tmp_path))
    monkeypatch.setattr(ec, "UPDATE_LOG", str(tmp_path / "logs" / "update.log"))
    monkeypatch.setattr(ec, "UPDATE_RESULT", str(tmp_path / "last-update.json"))
    monkeypatch.setattr(ec, "LEDGER", str(tmp_path / "deploy-history.jsonl"))
    monkeypatch.setattr(ec.subprocess, "Popen", ORIGINAL_POPEN)               # this test needs the real one, for the fake script only
    out = ec.update({"to": "v9.9.9"})
    assert out["ok"] and out["started"]
    result = tmp_path / "last-update.json"
    for _ in range(50):
        if '"done"' in result.read_text():
            break
        time.sleep(0.1)
    import json
    assert json.loads(result.read_text())["rc"] == 3 and json.loads(result.read_text())["to"] == "v9.9.9"
    assert "updating --to v9.9.9 --yes" in (tmp_path / "logs" / "update.log").read_text()
    rows = [json.loads(line) for line in (tmp_path / "deploy-history.jsonl").read_text().splitlines()]
    assert [r["state"] for r in rows] == ["pending", "failed"] and rows[0]["ref"] == rows[1]["ref"] == "v9.9.9" and rows[1]["rc"] == 3     # the ledger records start and outcome
    assert ec.ledger_tail(str(tmp_path / "deploy-history.jsonl"), 1)[0]["state"] == "failed"


def test_reboot_of_the_device_answers_first_and_detaches(monkeypatch):
    seen = []
    monkeypatch.setattr(ec, "in_container", lambda: False)
    monkeypatch.setattr(ec.subprocess, "Popen", lambda argv, **kw: seen.append((argv, kw)))
    out = ec.reboot()
    assert out["ok"] and "sleep 5" in seen[0][0][2] and "reboot" in seen[0][0][2] and seen[0][1]["start_new_session"] is True


def test_inside_a_container_the_device_reboot_needs_a_configured_host_path(monkeypatch):
    seen = []
    monkeypatch.setattr(ec, "in_container", lambda: True)
    monkeypatch.setattr(ec.subprocess, "Popen", lambda argv, **kw: seen.append(argv))
    monkeypatch.delenv("EFDI_HOST_REBOOT_CMD", raising=False)
    out = ec.reboot()
    assert not out["ok"] and "EFDI_HOST_REBOOT_CMD" in out["error"] and seen == []
    monkeypatch.setenv("EFDI_HOST_REBOOT_CMD", "ssh host reboot")
    assert ec.reboot()["ok"] and seen[0][2] == "sleep 5; ssh host reboot"


def test_restarting_the_container_only_works_inside_one(monkeypatch):
    seen = []
    monkeypatch.setattr(ec.subprocess, "Popen", lambda argv, **kw: seen.append(argv))
    monkeypatch.setattr(ec, "in_container", lambda: False)
    assert not ec.restart_pod()["ok"] and seen == []
    monkeypatch.setattr(ec, "in_container", lambda: True)
    assert ec.restart_pod()["ok"] and "kill -TERM 1" in seen[0][2]
    assert ec.execute({"action": "restart_pod"})["ok"]




def test_local_traffic_reads_the_feed_counters_and_survives_bad_files(tmp_path):
    (tmp_path / "edge-udp-ingress-asterix.json").write_text('{"frames_in": 10, "bytes_in": 900, "frames_out": 9, "bytes_out": 800, "since": 1700000000, "extra": "ignored"}')
    (tmp_path / "broken.json").write_text("{nope")
    (tmp_path / "text.json").write_text('"a string"')
    (tmp_path / "notes.txt").write_text("not json at all")
    (tmp_path / "bool.json").write_text('{"frames_in": true}')
    out = ec.local_traffic(str(tmp_path))
    assert out["edge-udp-ingress-asterix"] == {"frames_in": 10, "bytes_in": 900, "frames_out": 9, "bytes_out": 800, "since": 1700000000}
    assert set(out) == {"edge-udp-ingress-asterix", "bool"} and out["bool"] == {}      # nothing invented from a bad value, nothing from a broken file
    assert ec.local_traffic(str(tmp_path / "missing")) == {}


def test_os_update_runs_only_the_os_part_detached_and_answers_at_once(monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(ec, "STATE", str(tmp_path))
    monkeypatch.setattr(ec, "OS_RESULT", str(tmp_path / "last-os-update.json"))
    monkeypatch.setattr(ec, "UPDATE_LOG", str(tmp_path / "logs" / "update.log"))
    monkeypatch.setattr(ec, "LEDGER", str(tmp_path / "ledger.jsonl"))
    monkeypatch.setattr(ec.subprocess, "Popen", lambda argv, *a, **k: started.append(argv))
    answer = ec.execute({"action": "os_update", "args": {}})
    assert answer["ok"] and answer["started"]
    assert started and "--os-only" in started[0] and started[0][-3].endswith("update.sh")
    assert '"running"' in (tmp_path / "last-os-update.json").read_text()


def test_status_carries_the_os_facts(monkeypatch):
    monkeypatch.setattr(ec, "os_facts", lambda: {"pending": 3, "reboot_required": True})
    facts = ec.facts()
    assert facts["os"] == {"pending": 3, "reboot_required": True} and "last_os_update" in facts


def test_self_destruct_needs_this_hosts_name_and_never_runs_the_real_script(monkeypatch):
    import socket
    started = []
    monkeypatch.setattr(ec.subprocess, "Popen", lambda argv, **kw: started.append(argv))
    wrong = ec.execute({"action": "self_destruct", "args": {"confirm": "WIPE some-other-router"}})
    assert not wrong["ok"] and wrong["hostname"] == socket.gethostname() and started == []
    assert not ec.execute({"action": "self_destruct", "args": {}})["ok"] and started == []
    right = ec.execute({"action": "self_destruct", "args": {"confirm": "WIPE " + socket.gethostname()}})
    assert right["ok"] and started[0][-3:] == ["--execute", "--confirm", "WIPE " + socket.gethostname()] and started[0][-4].endswith("self-destruct.sh")


def test_self_destruct_in_a_container_runs_the_host_wipe_first_or_says_netbird_stays(monkeypatch):
    import socket
    started = []
    monkeypatch.setattr(ec.subprocess, "Popen", lambda argv, **kw: started.append(argv))
    monkeypatch.setattr(ec, "in_container", lambda: True)
    monkeypatch.delenv("EFDI_HOST_WIPE_CMD", raising=False)
    order = {"action": "self_destruct", "args": {"confirm": "WIPE " + socket.gethostname()}}
    pod_only = ec.execute(order)
    assert pod_only["ok"] and pod_only["scope"] == "pod only" and pod_only["netbird_wiped"] is False and "NOT wiped" in pod_only["note"]
    monkeypatch.setenv("EFDI_HOST_WIPE_CMD", "ssh root@192.168.1.1 sh /root/self-destruct-host.sh --execute --confirm 'WIPE rutc50'")
    both = ec.execute(order)
    assert both["netbird_wiped"] is True and "self-destruct-host.sh" in started[-1][2] and started[-1][2].index("self-destruct-host.sh") < started[-1][2].index('exec "$@"')
    monkeypatch.setattr(ec, "in_container", lambda: False)
    assert ec.execute(order)["scope"] == "host"


def test_a_malformed_command_is_answered_and_runs_nothing(monkeypatch):
    """The shared shape check comes before every action: nothing is started, written or run for a command it refuses."""
    def never(*a, **k):
        raise AssertionError("a refused command must not run anything")
    for name in ("running", "run_script", "run_command", "apply_settings", "service_log", "update", "os_update", "reboot", "restart_pod", "self_destruct"):
        monkeypatch.setattr(ec, name, never)
    for action, args in (("status", "x"), ("restart", {"service": "presence\n"}), ("logs", {"service": "presence", "lines": 501}), ("config", {"set": {"K": "x" * 201}}),
                         ("exec", {"argv": ["ls", ""]}), ("exec", {"argv": ["ls"], "timeout_s": 901}), ("update", {"to": "v1", "rollback": True}),
                         ("os_update", {"x": 1}), ("self_destruct", {"confirm": "WIPE a", "also": 1})):
        out = ec.execute({"action": action, "args": args})
        assert out["ok"] is False and "refused" not in out, (action, args)
    assert ec.execute({"action": "bogus"})["error"].startswith("unknown action")        # the gateway's "update the edge" hint matches this


def test_a_well_formed_command_still_meets_the_routers_own_list(monkeypatch):
    monkeypatch.setattr(ec, "run_script", lambda *a: (_ for _ in ()).throw(AssertionError("must not run")))
    assert ec.execute({"action": "restart", "args": {"service": "zenoh"}})["error"].startswith("service not restartable")


@pytest.fixture
def command(monkeypatch, tmp_path):
    """handle() with the signature check replaced."""
    monkeypatch.setattr(ec, "STATE", str(tmp_path))
    monkeypatch.setattr(ec, "COUNTER_FILE", str(tmp_path / "edge-control.counter"))
    monkeypatch.setattr(ec, "HELD_FILE", str(tmp_path / "edge-control.held"))
    monkeypatch.setattr(ec, "execute", lambda payload: {"ok": True})
    numbers = iter(range(1, 100))

    def run(action):
        monkeypatch.setattr(ec, "trusted", lambda raw, root: (b"", set()))
        monkeypatch.setattr(ec, "verify", lambda raw, **k: {"action": action, "counter": next(numbers)})
        return ec.handle(b"{}", b"")
    run.held = tmp_path / "edge-control.held"
    run.counter = tmp_path / "edge-control.counter"
    return run


def test_a_removed_router_is_held_until_a_gateway_commands_it_again(command):
    first = command("hold")
    assert first["ok"] and first["was_open"] is False and command.held.exists()
    assert command("status")["ok"] and not command.held.exists()
    again = command("hold")
    assert again["ok"] and again["was_open"] is True and command.held.exists()      # the gateway learns that somebody had opened it
    assert command("hold")["was_open"] is False


def test_the_hold_is_there_before_the_counter_that_opens_the_gate(command, monkeypatch):
    seen = []
    real = ec.write_counter
    monkeypatch.setattr(ec, "write_counter", lambda *a: (seen.append(command.held.exists()), real(*a)))
    command("hold")
    assert seen == [True]


def test_a_hold_that_cannot_be_written_is_not_confirmed(command):
    command.held.parent.chmod(0o500)
    try:
        answer = command("hold")
    finally:
        command.held.parent.chmod(0o700)
    assert answer["ok"] is False and not command.counter.exists()


def test_a_router_that_joined_with_an_older_version_does_not_obey_its_t2_any_more(monkeypatch, tmp_path):
    """That version wrote the T2 into the list as well."""
    monkeypatch.setattr(ec, "STATE", str(tmp_path))
    (tmp_path / "command-ca-t2.pem").write_bytes(b"t2")
    (tmp_path / "command-ca-gateway.pem").write_bytes(b"efdi")
    (tmp_path / "command-signers.json").write_text(json.dumps({"signers": [{"ca": "command-ca-t2.pem", "names": ["inter1"]}, {"ca": "command-ca-gateway.pem", "gateway": True}]}))
    monkeypatch.setattr(ec, "gateway_names", lambda raw: {"gateway4"})
    assert ec.trusted(b"{}", None) == (b"efdi", {"gateway4"})
