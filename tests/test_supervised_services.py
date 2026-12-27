"""The supervisor brings back every service of this router that died, and leaves alone what was stopped or is not configured. No service of the router listens
for commands on a port: the gateway's signed commands (edge-control) are the only way in."""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "compose" / "control"))

import admin_control as services  # noqa: E402
import supervisor  # noqa: E402

LAUNCHER = (ROOT / "scripts" / "start.sh").read_text(encoding="utf-8")
STARTED = re.search(r"^SERVICES=\((.*?)^\)", LAUNCHER, re.S | re.M).group(1).split()


@pytest.fixture
def router(tmp_path, monkeypatch):
    """An empty PID folder, a launcher that only notes what it is asked to start, and real processes that look like services."""
    asked, processes = [], []
    monkeypatch.setattr(services, "PID_DIR", tmp_path)
    monkeypatch.setattr(services, "_blocked", lambda: set())
    monkeypatch.setattr(services, "_run_script", lambda script, args: asked.append(args) or {"ok": True, "output": ""})
    monkeypatch.setattr(supervisor, "_wait_running", lambda name: True)
    monkeypatch.setattr(supervisor, "orphan_pids", lambda name: [])      # the real programs of another test that runs now

    class Router:
        started = asked

        @staticmethod
        def dead(name):
            gone = subprocess.Popen(["true"])
            gone.wait()
            (tmp_path / f"{name}.pid").write_text(f"{gone.pid}\n")

        @staticmethod
        def alive(name, script):
            process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", f"/edge/{script}"])
            processes.append(process)
            while script.encode() not in Path(f"/proc/{process.pid}/cmdline").read_bytes():      # the kernel fills it in a moment after the start
                pass
            (tmp_path / f"{name}.pid").write_text(f"{process.pid}\n")

    yield Router
    for process in processes:
        process.kill()
        process.wait()


def test_every_service_of_the_launcher_is_watched():
    assert set(STARTED) == set(services.SERVICE_NAMES)
    assert set(supervisor.supervisable()) == set(STARTED) - {"zenoh", "supervisor"}      # Docker or its own watchdog restarts the router


@pytest.mark.parametrize("name", sorted(set(STARTED) - {"zenoh", "supervisor", "edge-translate"}))
def test_a_service_that_died_is_started_again_and_a_stopped_one_is_not(router, name):
    supervisor.sweep({}, False, False, False)
    assert router.started == []
    router.dead(name)
    supervisor.sweep({}, False, False, False)
    assert router.started == [["--service", name]]


def test_a_number_that_now_belongs_to_another_program_counts_as_dead(router):
    router.alive("edge-control", "something/else.py")
    assert services._service_status("edge-control")["status"] == "crashed"
    router.alive("edge-control", "compose/control/edge_control.py")
    assert services._service_status("edge-control")["status"] == "running"


def test_one_dead_translator_is_enough(router):
    router.alive("edge-translate-cat34", "transformer/main.py cat34@zenoh")
    router.alive("edge-translate-cat48", "transformer/main.py cat48@zenoh")
    assert services._service_status("edge-translate")["running"] is True
    router.dead("edge-translate-cat48")
    supervisor.sweep({}, False, False, False)
    assert router.started == [["--service", "edge-translate"]]


def test_a_dead_service_that_is_switched_off_stays_off(router, monkeypatch):
    monkeypatch.setattr(services, "_blocked", lambda: {"edge-translate"})
    router.dead("edge-translate-cat48")
    supervisor.sweep({}, False, False, False)
    assert router.started == []


def test_the_launcher_says_what_is_switched_off():
    env = {**os.environ, "EDGE_TRANSLATE": "0", "EFDI_NONINTERACTIVE": "1"}
    said = subprocess.run(["bash", str(ROOT / "scripts" / "start.sh"), "--check-all"], capture_output=True, text=True, env=env, timeout=60).stdout
    assert {line.split("\t")[0] for line in said.splitlines() if "\t" in line} == set(STARTED) and "edge-translate\tblocked" in said


def test_nothing_on_the_router_listens_for_commands_on_a_port():
    for path in [*(ROOT / "compose" / "control").glob("*.py"), *(ROOT / "scripts").glob("*.sh"), ROOT / "compose" / ".env.example"]:
        text = "".join(line for line in path.read_text(encoding="utf-8").splitlines(True) if not line.startswith("RETIRED_KEYS=") and " unset " not in line)      # these two lines take them away
        assert not re.search(r"HTTPServer|socketserver|EFDI_CONTROL_|EFDI_SHELL_CONTROL|ZENOH_ADMIN_SECRET_KEY", text), path.name


def test_both_scripts_take_the_same_retired_settings_out_of_an_old_file():
    lines = [re.search(r"^RETIRED_KEYS=.*$", (ROOT / "scripts" / name).read_text(encoding="utf-8"), re.M).group(0) for name in ("install.sh", "update.sh")]
    assert lines[0] == lines[1]
