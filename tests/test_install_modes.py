"""scripts/install.sh to its end, in a copy of the repository: a router on its own needs no gateway, certificate or mesh network, and one with a gateway waits for it."""
import shutil
import subprocess
from pathlib import Path

import pytest

from test_data_doors import free_port

ROOT = Path(__file__).resolve().parents[1]


def script(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(0o755)


@pytest.fixture
def machine(tmp_path):
    if not shutil.which("envsubst"):
        pytest.skip("envsubst is not installed")
    repo, tools, state = tmp_path / "repo", tmp_path / "bin", tmp_path / "state"
    for folder in ("scripts", "examples"):
        shutil.copytree(ROOT / folder, repo / folder)
    (repo / "compose").mkdir()
    shutil.copy(ROOT / "compose" / "docker-compose.yml", repo / "compose" / "docker-compose.yml")
    (repo / "transformer").mkdir()
    (repo / "transformer" / "main.py").write_text("")
    script(repo / "scripts" / "start.sh", "exit 0")
    script(repo / "compose" / "venv" / "bin" / "pip", "exit 0")
    script(tools / "sudo", 'case "$*" in *firewall.py*) echo "$*" >>"$HOME/firewall.txt"; exit "${FIREWALL_EXIT:-0}" ;; esac; case "$1" in tee) cat >/dev/null; exit 0 ;; systemctl|chgrp) exit 0 ;; esac; exec "$@"')
    script(tools / "docker", 'echo "Docker version 1.0, build x"')
    for name in ("gcc", "shellcheck", "gitleaks", "dnf", "apt-get", "netbird", "needs-restarting", "systemctl"):
        script(tools / name, "exit 0")

    def install(**answers):
        done = subprocess.run(["bash", str(repo / "scripts" / "install.sh")], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL, start_new_session=True,
                              env={"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(tmp_path), "USER": "op", "POD_STATE_DIR": str(state), "EFDI_INSTALL_UNATTENDED": "1",
                                   "EFDI_INSTALL_YES": "1", "EFDI_INSTALL_ACTION": "reconfigure", "EFDI_OS_AUTO_SECURITY": "0", "PARTNER_NAMESPACE": "a-edge",
                                   "UDP_INGRESS_BIND": "10.0.0.1", "UDP_INGRESS_ALLOW_SOURCE": "10.0.0.0/29", **answers})
        settings = repo / "compose" / ".env"
        found = dict(line.split("=", 1) for line in settings.read_text().splitlines() if "=" in line and not line.startswith("#")) if settings.exists() else {}
        router = state / "zenoh" / "config.json5"
        return done.returncode, done.stdout + done.stderr, found, router.read_text() if router.exists() else ""
    install.state = state
    install.settings = repo / "compose" / ".env"
    return install


def certificates(state: Path) -> None:
    folder = state / "certs" / "efdi"
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "2", "-subj", "/CN=a-edge",
                    "-keyout", str(folder / "a-edge-key.pem"), "-out", str(folder / "a-edge-cert.pem")], check=True, capture_output=True)
    shutil.copy(folder / "a-edge-cert.pem", folder / "efdi-ca-root.pem")


def test_on_its_own_it_installs_without_gateway_certificate_or_mesh(machine):
    a, b, inside = free_port(), free_port(), free_port()
    code, text, settings, router = machine(EDGE_MODE="standalone", UDP_INGRESS_PORT=f"{a},{b}", EDGE_LOCAL_PORTS=str(inside))
    assert code == 0, text[-1500:]
    assert settings["EDGE_MODE"] == "standalone" and settings["UDP_INGRESS_PORT"] == f"{a},{b}" and settings["EDGE_LOCAL_PORTS"] == f"udp:{inside}"
    assert not settings.get("GATEWAY_WEBUI_URL") and "EDGE_REQUIRE_ENROLLED" not in settings
    assert 'endpoints: ["tcp/127.0.0.1:7448"]' in router and "endpoints: []" in router
    assert not list((machine.state / "zenoh" / "tls").glob("*"))


def test_on_its_own_with_only_a_port_inside_the_machine(machine):
    inside = free_port()
    code, text, settings, _ = machine(EDGE_MODE="standalone", UDP_INGRESS_PORT="none", EDGE_LOCAL_PORTS=f"aartos:{inside}", UDP_INGRESS_BIND="", UDP_INGRESS_ALLOW_SOURCE="")
    assert code == 0, text[-1500:]
    assert settings["UDP_INGRESS_PORT"] == "none" and settings["EDGE_LOCAL_PORTS"] == f"aartos:{inside}"


def test_on_its_own_it_can_send_to_another_zenoh_router_with_a_certificate(machine):
    certificates(machine.state)
    code, text, settings, router = machine(EDGE_MODE="standalone", UDP_INGRESS_PORT=str(free_port()), ZENOH_FABRIC_ENDPOINT="tls/192.0.2.9:7447")
    assert code == 0, text[-1500:]
    assert 'endpoints: ["tls/192.0.2.9:7447"]' in router and "tls/0.0.0.0:7447" in router
    assert '"wide-interest", "no-data-from-above"]' in router
    assert (machine.state / "zenoh" / "tls" / "router-cert.pem").exists()


def test_joining_a_gateway_later_closes_the_gate_again(machine):
    port = str(free_port())
    assert machine(EDGE_MODE="standalone", UDP_INGRESS_PORT=port)[0] == 0
    certificates(machine.state)
    code, text, settings, router = machine(EDGE_MODE="gateway", UDP_INGRESS_PORT=port, GATEWAY_WEBUI_URL="https://gateway.example.org", ZENOH_FABRIC_ENDPOINT="tls/192.0.2.1:7447",
                                           EFDI_INSTALL_CONNECT="no", EFDI_RENEW_URLS="http://192.0.2.2:8000 http://192.0.2.3:8000")
    assert code == 0, text[-1500:]
    assert settings["EDGE_MODE"] == "gateway" and settings["GATEWAY_WEBUI_URL"] == "https://gateway.example.org"
    assert settings["EFDI_RENEW_URLS"] == "http://192.0.2.2:8000 http://192.0.2.3:8000"
    assert 'endpoints: ["tls/192.0.2.1:7447"]' in router and '"wide-interest"]' in router          # the gateway's commands come in


def test_it_dials_every_gateway_of_the_list(machine):
    """With one address the data stops with that gateway; scripts/edge.py took a list already, the Debian installer did not."""
    certificates(machine.state)
    answers = dict(EDGE_MODE="gateway", UDP_INGRESS_PORT=str(free_port()), GATEWAY_WEBUI_URL="https://gateway.example.org", EFDI_INSTALL_CONNECT="no")
    code, text, settings, router = machine(**answers, ZENOH_FABRIC_ENDPOINT="tls/192.0.2.1:7447  tls/192.0.2.2:7447")
    assert code == 0, text[-1500:]
    assert settings["ZENOH_FABRIC_ENDPOINT"] == "tls/192.0.2.1:7447 tls/192.0.2.2:7447"
    assert 'endpoints: ["tls/192.0.2.1:7447","tls/192.0.2.2:7447"]' in router
    code, text, settings, router = machine(**answers)          # an update asks nothing: the list stays
    assert code == 0 and 'endpoints: ["tls/192.0.2.1:7447","tls/192.0.2.2:7447"]' in router, text[-1500:]


@pytest.mark.parametrize("second,reason", [("tls/nowhere.example.org:7447", "does not resolve"), ("192.0.2.2:7447", "tls/<address>:<port>"), ('tls/192.0.2.2:7447",x', "tls/<address>:<port>")])
def test_one_bad_address_of_the_list_ends_the_install_with_its_reason(machine, second, reason):
    certificates(machine.state)
    code, text, *_ = machine(EDGE_MODE="gateway", UDP_INGRESS_PORT=str(free_port()), GATEWAY_WEBUI_URL="https://gateway.example.org", EFDI_INSTALL_CONNECT="no",
                             ZENOH_FABRIC_ENDPOINT=f"tls/192.0.2.1:7447 {second}")
    assert code == 2 and reason in text, text[-1500:]


def test_through_a_t2_it_needs_a_certificate_but_no_mesh_or_gateway_address(machine):
    answers = dict(EDGE_MODE="stack", EDGE_PARENT="t2", UDP_INGRESS_PORT=str(free_port()), ZENOH_FABRIC_ENDPOINT="tls/192.0.2.7:7447")
    code, text, settings, _ = machine(**answers)
    assert code != 0 and "EFDI_STEP_CA_URL" in text and "enrol with the gateway" not in text and not settings, text[-1500:]
    certificates(machine.state)
    code, text, settings, router = machine(**answers)
    assert code == 0, text[-1500:]
    assert settings["EDGE_MODE"] == "t2" and not settings["GATEWAY_WEBUI_URL"] and "NetBird connected" not in text
    assert 'endpoints: ["tls/192.0.2.7:7447"]' in router and '"wide-interest"]' in router          # the gateway's commands come in through the T2
    assert "drops its data until the gateway's first command" in text


@pytest.mark.parametrize("answers,mode", [({"EDGE_MODE": "1"}, "gateway"), ({"EDGE_MODE": "stack", "EDGE_PARENT": "1"}, "gateway"), ({"EDGE_MODE": "1", "EDGE_PARENT": "2"}, "t2"),
                                          ({"EDGE_MODE": "t2"}, "t2")])
def test_a_stack_goes_to_the_gateway_directly_or_through_a_t2(machine, answers, mode):
    certificates(machine.state)
    code, text, settings, _ = machine(UDP_INGRESS_PORT=str(free_port()), GATEWAY_WEBUI_URL="https://gateway.example.org", ZENOH_FABRIC_ENDPOINT="tls/192.0.2.1:7447",
                                      EFDI_INSTALL_CONNECT="no", **answers)
    assert code == 0 and settings["EDGE_MODE"] == mode, text[-1500:]


def test_an_answer_file_from_before_the_question_means_a_gateway(machine):
    code, text, settings, _ = machine(UDP_INGRESS_PORT=str(free_port()), EFDI_INSTALL_CONNECT="no")
    assert code == 2 and "GATEWAY_WEBUI_URL" in text and "EDGE_MODE" not in settings


@pytest.mark.parametrize("answers,reason", [({"UDP_INGRESS_PORT": "443"}, "belongs to the system"), ({"UDP_INGRESS_PORT": "none"}, "no port"), ({"EDGE_MODE": "lab"}, "1 or 2")])
def test_a_wrong_answer_ends_the_install_with_its_reason(machine, answers, reason):
    code, text, settings, _ = machine(**{"EDGE_MODE": "standalone", **answers})
    assert code == 2 and text.count(reason) == 1 and not settings, text[-600:]


def test_a_new_install_keeps_the_ports_and_recognised_formats_it_had(machine):
    port, inside = str(free_port()), free_port()
    assert machine(EDGE_MODE="standalone", UDP_INGRESS_PORT=port, EDGE_LOCAL_PORTS=f"aartos:{inside}")[0] == 0
    machine.settings.write_text(machine.settings.read_text().replace("UDP_INGRESS_DISPATCH=asterix,cot,nvg,json", "UDP_INGRESS_DISPATCH=asterix"))
    code, text, settings, _ = machine()
    assert code == 0, text[-1500:]
    assert (settings["EDGE_MODE"], settings["UDP_INGRESS_PORT"], settings["EDGE_LOCAL_PORTS"], settings["UDP_INGRESS_DISPATCH"]) == ("standalone", port, f"aartos:{inside}", "asterix")


@pytest.mark.parametrize("change,kept", [({}, True), ({"PARTNER_NAMESPACE": "b-edge"}, False), ({"NAMESPACE_PREFIX": "xx/other"}, False)])
def test_an_approval_does_not_go_with_the_machine_to_another_name(machine, change, kept):
    certificates(machine.state)
    for old in ("cert", "key"):
        shutil.copy(machine.state / f"certs/efdi/a-edge-{old}.pem", machine.state / f"certs/efdi/b-edge-{old}.pem")
    answers = dict(EDGE_MODE="gateway", UDP_INGRESS_PORT=str(free_port()), GATEWAY_WEBUI_URL="https://gateway.example.org", ZENOH_FABRIC_ENDPOINT="tls/192.0.2.1:7447",
                   EFDI_INSTALL_CONNECT="no", NAMESPACE_PREFIX="xx/org")
    assert machine(**answers)[0] == 0
    counter = machine.state / "edge-control.counter"
    counter.write_text("7")
    code, text, _, _ = machine(**{**answers, **change})
    assert code == 0 and counter.exists() == kept, text[-1500:]


@pytest.mark.parametrize("system,there,exit_code,called,says", [
    ("debian", False, "0", True, "Firewall"), ("debian", False, "1", True, "firewall is not set"), ("debian", True, "0", False, "already has"), ("arch", False, "0", False, "")])
def test_on_debian_it_sets_the_firewall_unless_there_is_one(machine, tmp_path, system, there, exit_code, called, says):
    """A firewall of bootstrap.sh or the playbook knows more (the administrators' networks): it stays. One that is refused does not stop the install."""
    rules, release = tmp_path / "firewall.nft", tmp_path / "os-release"
    release.write_text(f"ID={system}\n")
    if there:
        rules.write_text("")
    code, text, _, _ = machine(EDGE_MODE="standalone", UDP_INGRESS_PORT=str(free_port()), EFDI_OS_RELEASE=str(release), EFDI_FIREWALL_RULES=str(rules), FIREWALL_EXIT=exit_code)
    asked = tmp_path / "firewall.txt"
    assert code == 0 and asked.exists() == called and says in text, text[-1500:]
    assert not called or "--settings" in asked.read_text() and "compose/.env" in asked.read_text()
