"""scripts/start.sh: which services fit the way a router is set up."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def ready(tmp_path, **settings):
    root = tmp_path / "root.pem"
    root.write_text("x")
    env = {**{k: v for k, v in os.environ.items() if not k.startswith(("EDGE_", "EFDI_", "UDP_"))}, "POD_STATE_DIR": str(tmp_path), "PARTNER_NAMESPACE": "a-edge",
           "EDGE_CONTROL_ROOT": str(root), **settings}
    said = subprocess.run(["bash", str(ROOT / "scripts" / "start.sh"), "--check-all"], capture_output=True, text=True, env=env, timeout=60).stdout
    return {line.split("\t")[0] for line in said.splitlines() if "\tready" in line}


def test_a_router_on_its_own_has_nobody_to_take_commands_from(tmp_path):
    assert "edge-control" in ready(tmp_path) and "edge-control" not in ready(tmp_path, EDGE_MODE="standalone")
    assert "edge-control" in ready(tmp_path, EDGE_MODE="t2")


@pytest.mark.parametrize("settings,wanted", [({}, False), ({"EDGE_TRANSLATE": "1"}, True), ({"EDGE_LOCAL_PORTS": "udp:50010"}, False), ({"EDGE_LOCAL_PORTS": "udp:50010,aartos:54664"}, True),
                                             ({"EDGE_MODE": "standalone"}, True), ({"EDGE_MODE": "standalone", "EDGE_TRANSLATE": "0"}, False), ({"EDGE_MODE": "t2"}, False)])
def test_the_translator_runs_where_there_is_something_only_it_reads(tmp_path, settings, wanted):
    assert ("edge-translate" in ready(tmp_path, **settings)) is wanted


def routes(**settings):
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("EDGE_")}, **settings}
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "edge.py"), "routes"], capture_output=True, text=True, env=env, timeout=30, check=True).stdout.split()


def test_on_its_own_every_format_it_recognises_is_translated():
    """There is no gateway behind it that would do it."""
    alone = routes(EDGE_MODE="standalone", EDGE_LOCAL_PORTS="aartos:54664")
    assert {"cat34@zenoh", "cat48@zenoh", "cat62@zenoh", "cat129@zenoh", "cot@zenoh", "nvg@zenoh", "generic_json@zenoh", "aartos"} <= set(alone)
    assert routes(EDGE_MODE="standalone", EDGE_TRANSLATE_CATEGORIES="62") == ["cat62@zenoh", "cot@zenoh", "nvg@zenoh", "generic_json@zenoh"]
    assert routes(EDGE_MODE="standalone", EDGE_TRANSLATE="0") == []


def test_in_a_stack_the_gateway_translates_unless_told_otherwise():
    assert routes() == routes(EDGE_MODE="t2") == []
    assert routes(EDGE_MODE="gateway", EDGE_TRANSLATE="1", EDGE_LOCAL_PORTS="aartos:1") == ["cat34@zenoh", "cat48@zenoh", "cot@zenoh", "aartos"]


def test_the_menu_starts_only_what_is_set_up():
    start = (ROOT / "scripts" / "start.sh").read_text()
    loop = start[start.index("Starting selected services"):]
    assert loop.index("svc_ready") < loop.index('launch "$svc"')


def test_a_service_of_this_machine_does_not_search_the_network_for_routers():
    """It knows its router (loopback). A search would open a multicast port on every network card."""
    for folder in ("compose", "compose/control"):
        sys.path.insert(0, str(ROOT / folder))
    from protocols.vendors.random.gateway import make_config
    assert make_config("tcp/127.0.0.1:7448").get_json("scouting/multicast/enabled") == "false"


def test_the_session_check_of_update_sh_can_load_its_module():
    """It hides what Python says. A module that cannot load then reads as "the router refuses sessions", and every update fails."""
    lines = (ROOT / "scripts" / "update.sh").read_text().splitlines()
    at = next(i for i, line in enumerate(lines) if "open_session().close()" in line)
    path = lines[at - 1].split('PYTHONPATH="')[1].split('"')[0].replace("$ROOT", str(ROOT))
    load = lines[at].split("'")[1].replace("open_session().close()", "print(open_session.__name__)")
    said = subprocess.run([sys.executable, "-c", load], capture_output=True, text=True, timeout=60, env={**os.environ, "PYTHONPATH": path, "EFDI_LOG_STAMP": "0"})
    assert said.returncode == 0 and "open_session" in said.stdout, said.stderr


def test_start_sh_reads_the_formats_and_nothing_else():
    """Its Python stamps the time on every line of a service's log; "2026-12-23T10:56:08+0000" once arrived as the name of a format."""
    line = next(line for line in (ROOT / "scripts" / "start.sh").read_text().splitlines() if '/scripts/edge.py" routes' in line)
    env = {**os.environ, "PYTHON": sys.executable, "SCRIPT_DIR": str(ROOT), "PYTHONPATH": str(ROOT / "compose"), "EDGE_MODE": "standalone", "EDGE_TRANSLATE_CATEGORIES": "62",
           "EDGE_LOCAL_PORTS": ""}
    env.pop("EFDI_LOG_STAMP", None)
    said = subprocess.run(["bash", "-c", line + '\nprintf "%s" "$routes"'], capture_output=True, text=True, env=env, timeout=30, check=True).stdout
    assert said.split() == ["cat62@zenoh", "cot@zenoh", "nvg@zenoh", "generic_json@zenoh"]


def test_the_translator_gets_every_package_it_needs():
    """On Debian start.sh installs them on first use: compose/requirements-translate.txt on top of requirements.txt."""
    def names(file):
        return {line.split("==")[0].strip().lower() for line in file.read_text().splitlines() if line.strip() and not line.startswith("#") and "win32" not in line}
    assert names(ROOT / "transformer/requirements.txt") <= names(ROOT / "compose/requirements.txt") | names(ROOT / "compose/requirements-translate.txt")
    check = next(line for line in (ROOT / "scripts/start.sh").read_text().splitlines() if "import grpc_tools.protoc" in line)
    assert "defusedxml" in check                    # a router installed before this got only the first package


def test_the_router_stops_at_once():
    """zenohd ignores the stop signal as process 1: Docker then waits 10 s and kills it, an outage at every restart. With init it is not process 1."""
    compose = Path(__file__).resolve().parents[1] / "compose" / "docker-compose.yml"
    router = compose.read_text().split("\n  zenoh-router:\n")[1].split("\n    volumes:")[0]
    assert "\n    init: true " in router
