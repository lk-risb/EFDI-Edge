"""Without the pieces of a full stack: behind a T2 that has no gateway, on other ports, with other names, with its own list of CAs."""

import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys

import pytest
import yaml

from test_data_doors import free_port
from test_edge_everywhere import identities
from test_install_modes import certificates, machine  # noqa: F401 - machine is a fixture

ROOT = pathlib.Path(__file__).resolve().parents[1]
EDGE = ROOT / "scripts" / "edge.py"
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "compose" / "control"), str(ROOT / "compose")]


def clean_env(state, **more):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("EDGE_", "EFDI_", "UDP_", "ZENOH_", "PARTNER_", "NAMESPACE_"))}
    return {**env, "EFDI_INSTALL_UNATTENDED": "1", "POD_STATE_DIR": str(state), "EDGE_ENV_FILE": str(state / "edge.env"), **more}


def join_file(tmp_path, gateway_signer=None, **changes):
    """The join file of a T2 whose token is used already: the certificate is in place."""
    certs = tmp_path / "certs"
    if not certs.exists():
        identities(certs, "a-edge")
        identities(tmp_path / "gateway", "gateway1")
    ca = (certs / "efdi-ca-root.pem").read_text()
    signers = [{"ca": ca, "names": ["inter1"]}]
    if gateway_signer:
        signers.append({"ca": (tmp_path / "gateway" / "efdi-ca-root.pem").read_text(), "pattern": gateway_signer})
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    join = {"version": 1, "name": "a-edge", "org": "xx/org", "root": "xx/org/inter1/a-edge", "endpoints": ["tls/192.0.2.20:7447"],
            "ca_url": "https://192.0.2.20:9000", "ca_fingerprint": x509.load_pem_x509_certificate(ca.encode()).fingerprint(hashes.SHA256()).hex(),
            "signers": signers, "allowed_signers": "", **changes}
    (tmp_path / "join.json").write_text(json.dumps(join))
    return tmp_path / "join.json"


def configure(tmp_path, join=None, **answers):
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    env = clean_env(state, EFDI_CERT_DIR=str(tmp_path / "certs"), UDP_INGRESS_PORT="none", EDGE_LOCAL_PORTS=f"udp:{free_port()}",
                    ZENOH_LOCAL_TCP_PORT=str(free_port(socket.SOCK_STREAM)), **answers)
    command = [sys.executable, str(EDGE), "configure", *(["--join", str(join)] if join else [])]
    done = subprocess.run(command, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)
    file = state / "edge.env"
    found = dict(line.split("=", 1) for line in file.read_text().splitlines() if "=" in line and not line.startswith("#")) if file.exists() else {}
    return done.returncode, done.stdout + done.stderr, found, state


def parts(found, state):
    import edge
    return set(edge.wanted(found, state))


def test_a_t2_without_a_gateway_gives_a_router_that_runs_on_its_own_and_sends_at_once(tmp_path):
    code, text, found, state = configure(tmp_path, join_file(tmp_path, gateway=False))
    assert code == 0, text
    assert found["EDGE_MODE"] == "standalone" and found["ZENOH_FABRIC_ENDPOINT"] == "tls/192.0.2.20:7447"
    assert found["EFDI_STEP_CA_URL"] == "https://192.0.2.20:9000" and found["NAMESPACE_PREFIX"] == "xx/org/inter1"
    assert "until the gateway approves" not in text
    router = (state / "zenoh" / "config.json5").read_text()
    assert "no-data-from-above" in router and "own-up" not in router
    assert parts(found, state) == {"router", "data-ports", "translate", "presence"}, "no commands; presence, or the T2 shows it as never seen"
    assert not (state / "command-ca-gateway.pem").exists()
    code, text, found, _ = configure(tmp_path)          # asked again, as `run` does after an update
    assert code == 0 and found["EDGE_MODE"] == "standalone" and found["ZENOH_FABRIC_ENDPOINT"] == "tls/192.0.2.20:7447", text


@pytest.mark.parametrize("value", [{}, {"gateway": True}, {"gateway": "false"}, {"gateway": 0}, {"gateway": None}])
def test_anything_but_a_plain_false_keeps_the_approval_gate(tmp_path, value):
    code, text, found, state = configure(tmp_path, join_file(tmp_path, "gateway[0-9]+", **value))
    assert code == 0 and found["EDGE_MODE"] == "t2" and "until the gateway approves" in text, text
    (tmp_path / "second").mkdir()
    code, text, found, _ = configure(tmp_path / "second", join_file(tmp_path / "second", **value))
    assert code == 2 and not found, "a damaged or old file that names no gateway is refused, not taken as one without"


def test_false_together_with_a_gateway_is_refused(tmp_path):
    code, text, found, _ = configure(tmp_path, join_file(tmp_path, "gateway[0-9]+", gateway=False))
    assert code == 2 and not found and "Traceback" not in text, text


def test_from_on_its_own_back_into_the_stack_the_gate_is_closed_again(tmp_path):
    code, text, _, state = configure(tmp_path, join_file(tmp_path, gateway=False))
    assert code == 0, text
    (state / "edge-control.counter").write_text("7")          # an approval from before this router ran on its own
    code, text, found, state = configure(tmp_path, join_file(tmp_path, "gateway[0-9]+"))
    assert code == 0 and found["EDGE_MODE"] == "t2", text
    assert not (state / "edge-control.counter").exists()
    assert {"commands", "presence"} <= parts(found, state) and "translate" not in parts(found, state)


@pytest.mark.parametrize("mode", [{"EDGE_MODE": "gateway"}, {"EDGE_MODE": "t2"}])
def test_the_ca_of_a_t2_without_gateway_never_becomes_one_that_commands(tmp_path, mode):
    code, text, _, _ = configure(tmp_path, join_file(tmp_path, gateway=False))
    assert code == 0, text
    code, text, found, _ = configure(tmp_path, **mode)
    assert code == 2 and found["EDGE_MODE"] == "standalone" and "T2" in text, text


def test_the_gateways_of_a_t2_may_be_called_something_else(tmp_path):
    import edge_control
    code, text, _, state = configure(tmp_path, join_file(tmp_path, "hub[0-9]+"))
    assert code == 0, text
    signer = json.loads((state / "command-signers.json").read_text())["signers"][0]
    assert signer["pattern"] == "hub[0-9]+"
    identities(tmp_path / "hub", "hub2")
    identities(tmp_path / "plain", "gateway1")
    message = lambda folder, name: {"chain": (tmp_path / folder / f"{name}-cert.pem").read_text()}  # noqa: E731
    assert edge_control.gateway_names(message("hub", "hub2"), signer["pattern"]) == {"hub2"}
    assert edge_control.gateway_names(message("plain", "gateway1"), signer["pattern"]) == set()
    assert edge_control.gateway_names(message("plain", "gateway1")) == {"gateway1"}


@pytest.mark.parametrize("pattern", [".*", "inter[0-9]+", "inter1[0-9]+", "u1-inter-router[0-9]+", "inter1-router[0-9]+", "u1-inter-router1[0-9]+", "u1-inter", "a-edge", "gateway"])
def test_a_pattern_that_could_name_somebody_else_is_refused(tmp_path, pattern):
    code, text, found, _ = configure(tmp_path, join_file(tmp_path, pattern))
    assert code == 2 and not found, text


# ── ports, networks, CA lists and addresses that were one site's ──────────────

def test_the_reserved_ports_are_the_routers_own(tmp_path):
    def ask(port, **env):
        done = subprocess.run([sys.executable, str(ROOT / "scripts" / "data_ports.py"), "network", str(port)], capture_output=True, text=True, timeout=30, env=clean_env(tmp_path, **env))
        return done.returncode, done.stderr
    assert ask(7447)[0] == 2 and ask(7448)[0] == 2
    moved = {"ZENOH_LISTEN_PORT": "17447", "ZENOH_LOCAL_TCP_PORT": "17448"}
    assert ask(17447, **moved)[0] == 2 and ask(17448, **moved)[0] == 2
    assert ask(7447, **moved)[0] == 0 and ask(7448, **moved)[0] == 0
    (tmp_path / "edge.env").write_text("ZENOH_LISTEN_PORT=27447\n")
    assert ask(27447)[0] == 2


def test_install_keeps_the_ports_of_the_settings(machine):  # noqa: F811
    certificates(machine.state)
    answers = {"EDGE_MODE": "standalone", "UDP_INGRESS_PORT": "none", "EDGE_LOCAL_PORTS": str(free_port()), "UDP_INGRESS_BIND": "", "UDP_INGRESS_ALLOW_SOURCE": "",
               "ZENOH_FABRIC_ENDPOINT": "tls/192.0.2.9:7447"}
    code, text, settings, router = machine(**answers, ZENOH_LISTEN_PORT="17447", ZENOH_LOCAL_TCP_PORT="17448")
    assert code == 0, text[-1500:]
    code, text, settings, router = machine(**answers)          # run again with nothing said
    assert code == 0, text[-1500:]
    assert (settings["ZENOH_LISTEN_PORT"], settings["ZENOH_LOCAL_TCP_PORT"], settings["ZENOH_LOCAL_ENDPOINT"]) == ("17447", "17448", "tcp/127.0.0.1:17448")
    assert "tls/0.0.0.0:17447" in router and "tcp/127.0.0.1:17448" in router


def test_the_port_for_other_edges_and_its_network_are_settings(tmp_path):
    def shown(settings):
        (tmp_path / "edge.env").write_text(settings)
        return subprocess.run([sys.executable, str(ROOT / "scripts" / "firewall.py"), "--print", "--settings", str(tmp_path / "edge.env")],
                              capture_output=True, text=True, timeout=30).stdout
    assert "ip saddr { 100.64.0.0/10 } tcp dport 7447 accept" in shown("EDGE_MODE=gateway\n")
    assert "ip saddr { 198.51.100.0/24 } tcp dport 17447 accept" in shown("EDGE_MODE=gateway\nZENOH_LISTEN_PORT=17447\nEDGE_MESH_NET=198.51.100.0/24\n")
    alone = shown("EDGE_MODE=standalone\nZENOH_LISTEN_PORT=17447\n")
    assert "17447" not in alone and "7447" not in alone


def test_the_playbook_and_bootstrap_take_them_too():
    text = (ROOT / "ansible/roles/efdi_edge/tasks/firewall.yml").read_text()
    assert "efdi_mesh_net | default(" in text and "efdi_zenoh_port | default(" in text and "tcp/7447" not in text
    defaults = yaml.safe_load((ROOT / "ansible/inventory/group_vars/edges/main.yml").read_text())
    assert (defaults["efdi_mesh_net"], defaults["efdi_zenoh_port"]) == ("100.64.0.0/10", 7447)
    bootstrap = (ROOT / "scripts/bootstrap.sh").read_text()
    assert "${ZENOH_LISTEN_PORT:-7447}" in bootstrap and "${EDGE_MESH_NET:-100.64.0.0/10}" in bootstrap and '"${EDGE_MODE:-gateway}" != gateway' in bootstrap


OLD_CAS = "root:EFDI-Root-CA ca2 ca3 ca4"


def crl_install(tmp_path, settings, unit=None, systemd="units", print_only=("--print",)):
    repo = tmp_path / "repo"
    for name in ("scripts/install-crl-fetch.sh", "scripts/_env.sh", "scripts/pki/efdi-crl-fetch", "compose/docker-compose.yml"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, repo / name)
    (repo / "compose/.env").write_text(settings)
    (tmp_path / systemd).mkdir(exist_ok=True)
    if unit:
        (tmp_path / systemd / "efdi-crl-fetch.service").write_text(f"[Service]\nExecStart=/x /y /z '^a$$' '{unit}' http://192.0.2.80\n")
    tools = tmp_path / "bin"
    tools.mkdir(exist_ok=True)
    for name in ("systemctl", "docker", "sudo"):
        (tools / name).write_text("#!/bin/sh\ncat >/dev/null 2>&1 </dev/null\n")
        (tools / name).chmod(0o755)
    (tmp_path / "root.pem").write_text("x")
    done = subprocess.run(["bash", str(repo / "scripts/install-crl-fetch.sh"), *print_only], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                          env={"PATH": f"{tools}:{os.environ['PATH']}", "EFDI_SYSTEMD_DIR": str(tmp_path / systemd), "EFDI_CRL_ROOT": str(tmp_path / "root.pem"),
                               "POD_STATE_DIR": str(tmp_path / "state")})
    return done.returncode, done.stdout + done.stderr, (repo / "compose/.env").read_text()


def test_the_list_of_cas_is_the_sites_own(tmp_path):
    code, text, _ = crl_install(tmp_path, "EFDI_CRL_MIRRORS=http://192.0.2.80\n")
    assert code != 0 and "EFDI_CRL_CAS" in text and "EFDI-Root-CA" not in text, text
    code, text, _ = crl_install(tmp_path, "EFDI_CRL_MIRRORS=http://192.0.2.80\nEFDI_CRL_CAS=root:My-Root ca1\n")
    assert code == 0 and "'root:My-Root ca1'" in text, text


def test_a_router_that_relied_on_the_old_list_gets_it_written_and_keeps_its_check(tmp_path):
    code, text, settings = crl_install(tmp_path, "EFDI_CRL_MIRRORS=http://192.0.2.80\n", unit=OLD_CAS, print_only=())
    assert code == 0 and "written to compose/.env" in text, text
    assert f"\nEFDI_CRL_CAS={OLD_CAS}\n" in settings
    code, _, again = crl_install(tmp_path, settings, unit=OLD_CAS, print_only=())
    assert code == 0 and again == settings


@pytest.mark.parametrize("override,expected", [({}, "https://git.example.org/me/edge.git"), ({"EFDI_REPO_URL": "https://git.example.org/other.git"}, "https://git.example.org/other.git")])
def test_the_printed_clone_address_is_this_checkouts_own(tmp_path, override, expected):
    repo = tmp_path / "repo"
    (repo / "scripts/router").mkdir(parents=True)
    (repo / "docker/pod").mkdir(parents=True)
    for name in ("scripts/router/pod-run.sh", "docker/pod/Dockerfile", "docker/pod/entrypoint.sh"):
        shutil.copy(ROOT / name, repo / name)
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "docker").write_text("#!/bin/sh\n[ \"$1\" != ps ]\n")
    (tools / "docker").chmod(0o755)
    for command in (["init", "-q"], ["remote", "add", "origin", "https://git.example.org/me/edge.git"]):
        subprocess.run(["git", "-C", str(repo), *command], check=True)
    done = subprocess.run(["sh", str(repo / "scripts/router/pod-run.sh")], capture_output=True, text=True, timeout=30,
                          env={"PATH": f"{tools}:{os.environ['PATH']}", "HOME": str(tmp_path), **override})
    assert f"git clone {expected} " in done.stdout, done.stdout + done.stderr
    assert "lk-risb" not in done.stdout


def test_a_repository_with_its_own_list_supplies_it(tmp_path):
    """The script is shared with the gateway repository, which keeps its site's list in compose/crl-cas.default."""
    (tmp_path / "repo" / "compose").mkdir(parents=True)
    (tmp_path / "repo" / "compose" / "crl-cas.default").write_text("root:Site-Root ca9\n")
    code, text, _ = crl_install(tmp_path, "EFDI_CRL_MIRRORS=http://192.0.2.80\n")
    assert code == 0 and "'root:Site-Root ca9'" in text, text
    assert not (ROOT / "compose" / "crl-cas.default").exists()


def test_a_standalone_router_that_joined_nobody_runs_no_more_parts_than_before(tmp_path):
    import edge
    found = {"EDGE_MODE": "standalone", "ZENOH_FABRIC_ENDPOINT": "tls/192.0.2.20:7447"}
    assert "presence" not in edge.wanted(found, tmp_path)


def test_an_inventory_without_the_new_variables_still_works():
    text = "".join((ROOT / "ansible" / "roles" / "efdi_edge" / "tasks" / name).read_text() for name in ("firewall.yml", "install.yml"))
    for name, value in (("efdi_zenoh_port", "7447"), ("efdi_mesh_net", "'100.64.0.0/10'")):
        assert text.count(name) == text.count(f"{name} | default({value})") > 0, name
