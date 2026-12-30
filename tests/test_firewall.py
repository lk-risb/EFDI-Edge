"""scripts/firewall.py: what comes into an edge router on Debian. The packets are tested in a network namespace of their own: nothing of this machine changes."""
import importlib.util
import pathlib
import re
import shutil
import subprocess
import sys

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "firewall.py"
spec = importlib.util.spec_from_file_location("firewall", SCRIPT)
firewall = importlib.util.module_from_spec(spec)
spec.loader.exec_module(firewall)


def namespace_works():
    return bool(shutil.which("nft") and shutil.which("ip") and shutil.which("unshare")) and subprocess.run(
        ["unshare", "-rn", "nft", "list", "tables"], capture_output=True).returncode == 0


def show(*opens):
    return subprocess.run([sys.executable, str(SCRIPT), "--print", *opens], capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize("bad", ["tcp/0", "udp/70000", "sctp/5", "tcp/22;drop", "udp/50000@", "udp/50000@10.0.0.0/40", "udp/50000@x; accept", "udp/none"])
def test_a_bad_rule_is_refused_before_anything_changes(bad):
    done = show("tcp/22", bad)
    assert done.returncode == 2 and not done.stdout and "Traceback" not in done.stderr


def test_it_refuses_to_run_without_a_way_in_for_ssh():
    done = show("udp/50000")
    assert done.returncode == 2 and "tcp/22" in done.stderr


def test_without_an_address_only_private_networks_and_netbird_come_in():
    rules = show("tcp/22", "udp/50000@192.0.2.0/29,192.0.2.64/29").stdout
    assert "ip saddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10 } tcp dport 22 accept" in rules
    assert "ip saddr { 192.0.2.0/29, 192.0.2.64/29 } udp dport 50000 accept" in rules


def test_without_nftables_it_says_what_to_install(tmp_path):
    done = subprocess.run([sys.executable, str(SCRIPT), "tcp/22"], capture_output=True, text=True, env={"PATH": str(tmp_path)})
    assert done.returncode == 2 and "install nftables" in done.stderr and "Traceback" not in done.stderr, done.stderr


@pytest.mark.parametrize("line,out", [
    ("0 0 10.0.0.5:22 10.9.9.9:50514", None), ("0 0 [::ffff:10.0.0.5]:22 [::ffff:192.168.1.2]:50514", None), ("0 0 100.64.0.5%wt0:22 100.64.1.1:5", None),
    ("0 0 192.0.2.5:22 203.0.113.7:50514", "203.0.113.7"), ("0 0 10.0.0.5:2222 10.9.9.9:50514", "10.9.9.9"), ("0 0 [2001:db8::1]:22 [2001:db8::2]:5", "2001:db8::2")])
def test_the_person_who_is_connected_now_is_not_shut_out(line, out):
    """`line` is one of ss -Htn: an SSH session whose next login the rules would refuse."""
    opens = [firewall.parse("tcp/22")]
    assert firewall.shut_out([line], opens) == ([out] if out else [])
    assert out != "203.0.113.7" or firewall.shut_out([line], [*opens, firewall.parse("tcp/22@203.0.113.7/32")]) == []


@pytest.mark.skipif(not namespace_works(), reason="needs nft, ip and a user namespace")
def test_packets_from_allowed_senders_come_in_and_no_others(tmp_path):
    """Two namespaces with a cable between them; the sender uses an address of the sensor network, then one outside it."""
    (tmp_path / "rules.nft").write_text(show("tcp/22@10.1.0.2/32", "udp/50000@10.1.0.2/32").stdout)
    (tmp_path / "listen.py").write_text("""import socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("0.0.0.0", int(sys.argv[1]))); s.settimeout(3); print("up", flush=True)
try:
    while True: print(s.recvfrom(99)[0].decode(), flush=True)
except TimeoutError: pass
""")
    (tmp_path / "send.py").write_text("""import socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind((sys.argv[1], 0)); s.sendto(sys.argv[3].encode(), ("10.1.0.1", int(sys.argv[2])))
""")
    (tmp_path / "run.sh").write_text(f"""set -e
cd {tmp_path}
unshare -n sleep 20 & far=$!
until [ "$(readlink /proc/$far/ns/net)" != "$(readlink /proc/self/ns/net)" ] && [ "$(cat /proc/$far/comm)" = sleep ]; do sleep 0.1; done
ip link add near type veth peer name far netns $far
ip addr add 10.1.0.1/24 dev near; ip link set near up; ip link set lo up
nsenter -t $far -n sh -c 'ip addr add 10.1.0.2/24 dev far; ip addr add 10.1.0.3/24 dev far; ip link set far up'
nft -f rules.nft; nft -f rules.nft
{sys.executable} listen.py 50000 >a.txt & a=$!
{sys.executable} listen.py 50001 >b.txt & b=$!
until grep -q up a.txt && grep -q up b.txt; do sleep 0.1; done
nsenter -t $far -n sh -c '{sys.executable} send.py 10.1.0.3 50000 outsider; {sys.executable} send.py 10.1.0.2 50001 closed-port; {sys.executable} send.py 10.1.0.2 50000 sensor'
wait $a $b; kill $far
""")
    done = subprocess.run(["unshare", "-rn", "bash", str(tmp_path / "run.sh")], capture_output=True, text=True, timeout=40)
    assert (tmp_path / "a.txt").read_text().split() == ["up", "sensor"], done.stderr
    assert (tmp_path / "b.txt").read_text().split() == ["up"], done.stderr


def test_bootstrap_uses_it_and_lets_the_other_edges_of_the_mesh_in():
    text = (ROOT / "scripts/bootstrap.sh").read_text()
    assert "firewall.py" in text and "tcp/${ZENOH_LISTEN_PORT:-7447}@${EDGE_MESH_NET:-100.64.0.0/10}" in text and "table inet" not in text.replace("nft list table inet efdi_fw", "")


@pytest.mark.parametrize("way,mesh", [("install", True), ("join", False)])
def test_the_playbook_sets_it_before_the_router_is_installed(way, mesh):
    """Only on the way of a new install, so a run still changes nothing on an installed router. A router behind a T2 takes no connection."""
    tasks = yaml.safe_load((ROOT / f"ansible/roles/efdi_edge/tasks/{way}.yml").read_text())
    names = [t["name"] for t in tasks]
    at = next(i for i, t in enumerate(tasks) if str(t.get("ansible.builtin.include_tasks", "")).endswith("firewall.yml"))
    assert at < next(i for i, name in enumerate(names) if name.startswith("Install"))
    assert (tasks[at]["vars"]["efdi_firewall_mesh"] is True) == mesh
    assert "nftables" in yaml.safe_load((ROOT / "ansible/inventory/group_vars/edges/main.yml").read_text())["base_packages"]


@pytest.mark.parametrize("settings,rules", [
    ("EDGE_MODE=gateway\nUDP_INGRESS_PORT=50000,50010\nUDP_INGRESS_ALLOW_SOURCE=192.0.2.0/29\n",
     ["tcp/22", "tcp/7447@100.64.0.0/10", "udp/50000@192.0.2.0/29", "udp/50010@192.0.2.0/29"]),
    ("EDGE_MODE=t2\nUDP_INGRESS_PORT=50000\nUDP_INGRESS_ALLOW_SOURCE=\n", ["tcp/22", "udp/50000"]),
    ("EDGE_MODE=gateway\nEDGE_INSTALLED_BY=edge.py\nUDP_INGRESS_PORT=none\n", ["tcp/22"]),      # it takes no connection from other edges
    ("EDGE_MODE=standalone\nUDP_INGRESS_PORT=50000\n", ["tcp/22", "udp/50000"])])
def test_it_takes_the_ports_from_the_settings_of_the_router(tmp_path, settings, rules):
    (tmp_path / "edge.env").write_text("# made by the installer\n" + settings)
    assert show("--settings", str(tmp_path / "edge.env")).stdout == show(*rules).stdout != ""


def test_a_settings_file_that_is_not_there_changes_nothing(tmp_path):
    done = show("--settings", str(tmp_path / "edge.env"))
    assert done.returncode == 2 and not done.stdout and "Traceback" not in done.stderr


def test_the_unit_makes_no_ordering_cycle_at_boot():
    """An ordinary service starts after basic.target, and that waits for the network: systemd then left out sockets.target or the network at boot, to break the circle."""
    unit = firewall.UNIT_TEXT.splitlines()
    for line in ("DefaultDependencies=no", "Before=network-pre.target shutdown.target", "Conflicts=shutdown.target"):
        assert line in unit


@pytest.mark.parametrize("unit,sudo,runs,says", [
    ("[Unit]\nBefore=network-pre.target\n", 0, True, "OK"), ("[Unit]\nBefore=network-pre.target\n", 1, True, "WARN"),
    ("[Unit]\nDefaultDependencies=no\nBefore=network-pre.target\n", 0, False, "rc=0"), (None, 0, False, "rc=0")])
def test_an_update_replaces_a_unit_that_could_leave_docker_out_at_boot(tmp_path, unit, sudo, runs, says):
    """Edges installed before v0.2.1 have it, and an update changed only the program: a test edge started without Docker on 29 December."""
    if unit:
        (tmp_path / "unit").write_text(unit)
    (tmp_path / "sudo").write_text(f'#!/bin/sh\necho "$*" >> {tmp_path}/calls; exit {sudo}\n')
    (tmp_path / "sudo").chmod(0o755)
    step = re.search(r"^firewall_unit\(\) \{.*?^\}\nfirewall_unit\n", (ROOT / "scripts" / "update.sh").read_text(), re.M | re.S)[0]
    done = subprocess.run(["bash", "-euc", 'ok(){ echo "OK $*"; }; warn(){ echo "WARN $*"; }\n' + step + "echo rc=$?"], capture_output=True, text=True, timeout=30,
                          env={"PATH": f"{tmp_path}:/usr/bin:/bin", "ROOT": str(ROOT), "EFDI_FIREWALL_UNIT": str(tmp_path / "unit")})
    assert done.stdout.startswith(says) and done.stdout.endswith("rc=0\n"), done.stdout + done.stderr
    assert not runs or (tmp_path / "calls").read_text() == f"-n python3 -I {SCRIPT} --add\n"      # no port: every rule stays
    assert (tmp_path / "calls").exists() == runs
