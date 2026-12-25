"""Finding the ports that carry data: scripts/port_search.py listens (every protocol that the transformer or the relay knows is named by their code),
scripts/data_ports.py offers what it saw. Nothing is taken in without a yes."""
import json
import shutil
import socket
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import port_search  # noqa: E402

VECTORS = ROOT / "transformer" / "tests" / "vectors"


def vector(path: str) -> bytes:
    found = json.loads((VECTORS / path).read_text(encoding="utf-8"))
    return bytes.fromhex(found["input_hex"]) if "input_hex" in found else found["input"].encode()


ASTERIX = vector("cat48/polar-report.json")
COT = vector("cot/friendly-ground-unit.json")
NVG = vector("nvg/point-with-app6-symbol.json")
JSON = vector("generic_json/drone-with-position.json")
NFFI = vector("nffi/friendly-track-with-bearing-and-speed.json")
UNKNOWN = b"\xfd\x09\x00\x00\x01\x01\x01\x21\x00\x00" + bytes(12)      # a MAVLink 2 frame: the transformer reads no MAVLink


@pytest.mark.parametrize("payload,name", [(ASTERIX, "asterix"), (COT, "cot"), (NVG, "nvg"), (JSON, "json"), (NFFI, "nffi"), (UNKNOWN, "unknown"),
                                          (b"", "unknown"), (b'{"hello": "world"}', "unknown"), (b"[" * 60000, "unknown"),
                                          (b"\xfa\x00\x05ab", "unknown")])      # a category no decoder has, with a right length
def test_the_format_is_named_by_the_code_that_reads_it(payload, name):
    assert port_search.name(payload) == name


def test_a_nest_of_brackets_does_not_stop_the_relay():
    sys.path.insert(0, str(ROOT / "compose" / "bridges"))
    import recognise
    with pytest.raises(ValueError):
        recognise.DISPATCHERS["json"](b"[" * 60000, None)


def frame(src, dst, sport, dport, payload, fragment=0, protocol=17):
    udp = struct.pack(">HHHH", sport, dport, 8 + len(payload), 0) + payload
    return struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 1, fragment, 64, protocol, 0, socket.inet_aton(src), socket.inet_aton(dst)) + udp


def heard(packet, kind=0):
    return port_search.datagram(kind, packet)


def test_udp_for_this_machine_is_read():
    assert heard(frame("10.0.0.2", "10.0.0.1", 40000, 50001, b"x")) == (50001, "10.0.0.2", "10.0.0.1", b"x")


def test_a_fragment_counts_but_is_no_sample():
    assert heard(frame("10.0.0.2", "10.0.0.1", 40000, 50001, b"x", fragment=0x2000))[3] is None
    assert heard(frame("10.0.0.2", "10.0.0.1", 40000, 50001, b"x", fragment=0x0010)) is None


@pytest.mark.parametrize("sport,dport", [(40000, 53), (53, 40000), (40000, 67), (40000, 123), (123, 50001), (40000, 161), (40000, 514), (443, 50001),
                                         (40000, 5353), (40000, 1900), (40000, 3702), (40000, 5355), (40000, 7446), (40000, 7447), (40000, 7449),
                                         (51820, 50001), (40000, 51820), (3478, 50001)])
def test_the_ports_of_the_system_and_of_the_router_are_never_offered(sport, dport):
    assert heard(frame("10.0.0.2", "10.0.0.1", sport, dport, b"x")) is None


@pytest.mark.parametrize("packet,kind", [(frame("10.0.0.2", "10.0.0.1", 40000, 50001, b"x"), 3),           # for another host
                                         (frame("10.0.0.2", "10.0.0.1", 40000, 50001, b"x"), 4),           # going out
                                         (frame("10.0.0.2", "10.0.0.1", 40000, 50001, b"x", protocol=6), 0),
                                         (b"", 0), (b"\x45" + bytes(10), 0), (b"\x60" + bytes(60), 0), (b"\x4f" + bytes(30), 0)])
def test_other_and_broken_packets_are_passed_over(packet, kind):
    assert heard(packet, kind) is None


def test_a_flood_of_ports_and_sources_stays_small_and_the_sensor_stays():
    seen = port_search.Seen()
    for _ in range(3):
        seen.add(50001, "10.0.0.2", "10.0.0.1", ASTERIX, "network")
    for n in range(30000):
        seen.add(1024 + n % 30000, "10.{}.{}.9".format(n >> 8 & 255, n & 255), "10.0.0.1", bytes(2000), "network")
    rows = seen.rows()
    assert len(rows) <= port_search.MAX_KEYS
    assert sum(len(s) for row in rows for s in row["samples"]) <= port_search.MAX_SAMPLE_BYTES
    assert any(row["port"] == 50001 for row in rows)


def row(port, src="10.0.0.2", dst="10.0.0.1", kind="network", samples=(ASTERIX,), count=40, iface=""):
    return {"port": port, "src": src, "dst": dst, "kind": kind, "count": count, "iface": iface, "samples": list(samples)}


def look(rows, ours="", allow="", **more):
    return port_search.look(rows, 20, ours=ours, allow=allow, free=lambda port: True, **more)


def test_known_formats_are_chosen_and_unknown_ones_only_shown():
    found, settings = look([row(50001), row(50002, samples=[UNKNOWN]), row(50003, samples=[NFFI]),
                            row(50004, src="127.0.0.1", dst="127.0.0.1", kind="local", samples=[COT])])
    by_port = {item["port"]: item for item in found}
    assert [by_port[p]["format"] for p in (50001, 50002, 50003, 50004)] == ["asterix", "unknown", "nffi", "cot"]
    assert [by_port[p]["take"] for p in (50001, 50002, 50003, 50004)] == [True, False, False, True]
    assert by_port[50001]["pps"] == 2.0 and by_port[50004]["from"] == "this machine" and by_port[50001]["from"] == "10.0.0.2"
    assert settings == {"UDP_INGRESS_PORT": "50001", "EDGE_LOCAL_PORTS": "udp:50004", "UDP_INGRESS_ALLOW_SOURCE": "10.0.0.2/32"}


def test_two_sensors_on_two_ports_and_on_one():
    _, settings = look([row(50001), row(50001, src="10.0.0.3"), row(50002, src="10.0.0.4", samples=[COT])])
    assert settings["UDP_INGRESS_PORT"] == "50001,50002"
    assert settings["UDP_INGRESS_ALLOW_SOURCE"] == "10.0.0.2/32,10.0.0.3/32,10.0.0.4/32"


def test_the_allowed_senders_are_only_widened_by_what_is_shown():
    found, settings = look([row(50001), row(50002, src="10.9.9.9")], allow="10.0.0.0/29")
    assert settings["UDP_INGRESS_ALLOW_SOURCE"] == "10.0.0.0/29,10.9.9.9/32"
    assert "not in the allowed senders" in {item["port"]: item for item in found}[50002]["why"]


def test_a_port_already_held_is_not_offered_again():
    found, settings = look([row(50001), row(50002, src="127.0.0.1", dst="127.0.0.1", kind="local")], ours="50001,udp:50002")
    assert not any(item["take"] for item in found) and settings == {}
    found, settings = port_search.look([row(50001)], 20, free=lambda port: False)
    assert not found[0]["take"] and "another program" in found[0]["why"] and settings == {}


def test_multicast_and_broadcast_say_what_the_router_needs_to_receive_them():
    found, settings = look([row(50001, dst="239.1.2.3", kind="multicast", iface="10.0.0.1"), row(50002, dst="239.1.2.4", kind="multicast", iface="10.0.0.1"),
                            row(50003, dst="10.0.0.255", kind="broadcast")])
    assert settings["UDP_INGRESS_PORT"] == "50001,50003" and settings["UDP_INGRESS_BIND"] == "0.0.0.0"
    assert settings["UDP_INGRESS_MULTICAST_GROUP"] == "239.1.2.3" and settings["UDP_INGRESS_MULTICAST_INTERFACE"] == "10.0.0.1"
    assert "one multicast group" in {item["port"]: item for item in found}[50002]["why"]


def test_on_windows_and_macos_it_says_that_it_cannot_listen(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert port_search.listen(1) is None


SEND = """import socket, sys, time
payload, dst, port = bytes.fromhex(sys.argv[1]), sys.argv[2], int(sys.argv[3])
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
if dst.startswith("239."):
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(sys.argv[4]))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
for _ in range(60):
    try: s.sendto(payload, (dst, port))
    except OSError: pass
    time.sleep(0.1)
"""


@pytest.mark.skipif(not shutil.which("unshare") or not shutil.which("nft"), reason="needs user namespaces and nft")
def test_real_packets_are_found_behind_the_closed_firewall_and_a_yes_writes_them(tmp_path):
    """Two namespaces with a cable between them: a program here, sensors there (unicast, multicast, unknown), inbound default deny."""
    (tmp_path / "send.py").write_text(SEND)
    settings = tmp_path / ".env"
    settings.write_text("EDGE_MODE=standalone\nUDP_INGRESS_PORT=none\nEDGE_LOCAL_PORTS=\n")
    settings.chmod(0o600)
    rules = subprocess.run([sys.executable, str(ROOT / "scripts" / "firewall.py"), "--print", "tcp/22@10.1.0.2/32"], capture_output=True, text=True, check=True).stdout
    (tmp_path / "rules.nft").write_text(rules)
    python, send = sys.executable, tmp_path / "send.py"
    (tmp_path / "run.sh").write_text(f"""set -e
cd {tmp_path}
unshare -n sleep 40 & far=$!
until [ "$(readlink /proc/$far/ns/net)" != "$(readlink /proc/self/ns/net)" ] && [ "$(cat /proc/$far/comm)" = sleep ]; do sleep 0.1; done
ip link add near type veth peer name far netns $far
ip addr add 10.1.0.1/24 dev near; ip link set near up; ip link set lo up
nsenter -t $far -n sh -c 'ip addr add 10.1.0.2/24 broadcast 10.1.0.255 dev far; ip link set far up; ip link set lo up'
nft -f rules.nft
{python} {send} {ASTERIX.hex()} 127.0.0.1 50010 & p1=$!
nsenter -t $far -n {python} {send} {COT.hex()} 10.1.0.1 50011 & p2=$!
nsenter -t $far -n {python} {send} {UNKNOWN.hex()} 10.1.0.1 50012 & p3=$!
nsenter -t $far -n {python} {send} {ASTERIX.hex()} 239.7.7.7 50013 10.1.0.2 & p4=$!
echo y | {python} {ROOT}/scripts/data_ports.py change --listen 3 --settings {settings} >out.txt 2>&1
kill $p1 $p2 $p3 $p4 $far 2>/dev/null || true
""")
    done = subprocess.run(["unshare", "-rn", "bash", str(tmp_path / "run.sh")], capture_output=True, text=True, timeout=40)
    said = (tmp_path / "out.txt").read_text()
    written = dict(line.split("=", 1) for line in settings.read_text().splitlines() if "=" in line)
    assert written["EDGE_LOCAL_PORTS"] == "udp:50010", said + done.stderr
    assert written["UDP_INGRESS_PORT"] == "50011,50013" and written["UDP_INGRESS_ALLOW_SOURCE"] == "10.1.0.2/32"
    assert written["UDP_INGRESS_MULTICAST_GROUP"] == "239.7.7.7" and written["UDP_INGRESS_MULTICAST_INTERFACE"] == "10.1.0.1"
    assert written["UDP_INGRESS_BIND"] == "0.0.0.0" and written["EDGE_MODE"] == "standalone" and "50012" in said and "unknown" in said
    assert settings.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(not shutil.which("unshare"), reason="needs user namespaces")
@pytest.mark.parametrize("answer", ["n", ""])
def test_without_a_yes_nothing_is_written(tmp_path, answer):
    (tmp_path / "send.py").write_text(SEND)
    settings = tmp_path / ".env"
    settings.write_text("UDP_INGRESS_PORT=none\n")
    (tmp_path / "run.sh").write_text(f"""set -e
ip link set lo up
{sys.executable} {tmp_path}/send.py {ASTERIX.hex()} 127.0.0.1 50010 & p=$!
echo '{answer}' | {sys.executable} {ROOT}/scripts/data_ports.py change --listen 2 --settings {settings} >{tmp_path}/out.txt 2>&1
kill $p
""")
    subprocess.run(["unshare", "-rn", "bash", str(tmp_path / "run.sh")], capture_output=True, text=True, timeout=30)
    assert "50010" in (tmp_path / "out.txt").read_text() and settings.read_text() == "UDP_INGRESS_PORT=none\n"


def test_no_traffic_and_nothing_to_write(tmp_path):
    assert port_search.look([], 20) == ([], {})


def test_the_firewall_adds_a_port_and_keeps_every_rule_that_is_there(tmp_path):
    import firewall
    before = firewall.ruleset([firewall.parse(r) for r in ("tcp/22", "tcp/22@203.0.113.7/32", "udp/50000@10.0.0.0/29")])
    opens = firewall.merge(firewall.opened(before), [firewall.parse("udp/50001@10.1.0.2/32"), firewall.parse("udp/50000@10.0.0.0/29")])
    after = firewall.ruleset(opens)
    assert all(line in after for line in before.splitlines()) and "udp dport 50001 accept" in after
    assert firewall.ruleset(firewall.merge(firewall.opened(after), [])) == after and "igmp" in after


def test_the_installers_and_the_playbook_ask_before_they_take_and_only_report_without_a_person():
    install = (ROOT / "scripts" / "install.sh").read_text()
    assert install.index("data_ports find --listen") < install.index("ask UDP_INGRESS_PORT") and "UDP_INGRESS_MULTICAST_GROUP" in install
    assert "firewall.py\" --add" in install
    for name in ("install.yml", "join.yml"):
        assert "data_ports.py" in (ROOT / "ansible" / "roles" / "efdi_edge" / "tasks" / name).read_text()


# ── The shared data port (50000) stays the main way ─────────────────────────

@pytest.mark.parametrize("bind,doors", [
    ("10.0.0.1", [("10.0.0.1", "10.0.0.0/29"), ("127.0.0.1", "127.0.0.0/8")]),      # a program on this machine reaches 127.0.0.1 too
    ("0.0.0.0", [("0.0.0.0", "10.0.0.0/29,127.0.0.0/8")]),
    ("127.0.0.1", [("127.0.0.1", "10.0.0.0/29")])])
def test_the_shared_port_takes_programs_of_this_machine(bind, doors):
    from bridges import edge_udp_ingress_bridge as bridge
    args = bridge.arguments(["--bind", bind, "--port", "50000", "--allow-source", "10.0.0.0/29", "--local-ports", ""])
    assert [(address, ",".join(map(str, who))) for address, port, who in bridge.doors(args)] == doors


@pytest.mark.parametrize("now,rows,ports", [
    ({}, [row(50011)], "50000,50011"),                                          # found ports are added, the shared one stays
    ({"UDP_INGRESS_PORT": "50005"}, [row(50011)], "50005,50011"),
    ({"UDP_INGRESS_PORT": "none"}, [row(50011)], "50011"),                      # the person said there is none
    ({}, [row(50000)], None),                                                   # already the shared port: nothing new
    ({}, [row(50011, src="127.0.0.1", dst="127.0.0.1", kind="local")], None)])
def test_a_found_port_never_replaces_the_shared_one(monkeypatch, now, rows, ports):
    import data_ports
    monkeypatch.setattr(data_ports, "heard", lambda seconds: rows)
    monkeypatch.setattr(data_ports, "udp_is_free", lambda port: True)
    monkeypatch.setattr(data_ports, "find", lambda ours: "")
    assert data_ports.propose(1, now).get("UDP_INGRESS_PORT") == ports


from test_install_modes import machine, script  # noqa: E402,F401 - the installer in a copy of the repository


def test_a_second_install_restarts_the_data_relay_so_new_ports_open(machine):  # noqa: F811
    repo = machine.settings.parents[1]
    script(repo / "scripts" / "stop.sh", 'echo "stop $*" >>"$HOME/order.txt"')
    script(repo / "scripts" / "start.sh", 'echo "start $*" >>"$HOME/order.txt"')
    code, text, _, _ = machine(EDGE_MODE="standalone", UDP_INGRESS_PORT="50000")
    assert code == 0, text[-1500:]
    assert (repo.parent / "order.txt").read_text().split("\n")[-3:-1] == ["stop edge-udp-ingress", "start --restore"]


@pytest.mark.parametrize("now,allow", [({}, None),                                             # first install: the installer offers the LAN
                                       ({"UDP_INGRESS_ALLOW_SOURCE": "10.0.0.0/29"}, "10.0.0.0/29,10.9.9.9/32"),
                                       ({"UDP_INGRESS_PORT": "none"}, "10.9.9.9/32")])
def test_a_first_install_does_not_narrow_the_shared_port_to_one_sender(monkeypatch, now, allow):
    import data_ports
    monkeypatch.setattr(data_ports, "heard", lambda seconds: [row(50011, src="10.9.9.9")])
    monkeypatch.setattr(data_ports, "udp_is_free", lambda port: True)
    monkeypatch.setattr(data_ports, "find", lambda ours: "")
    assert data_ports.propose(1, now).get("UDP_INGRESS_ALLOW_SOURCE") == allow


def test_on_windows_the_search_ends_without_a_crash(monkeypatch):
    import data_ports
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delattr(port_search.os, "geteuid")
    monkeypatch.setattr(data_ports, "find", lambda ours: "")
    assert data_ports.propose(1, {}) == {}


def test_formats_are_named_the_same_outside_the_tests():
    """Plain Python with the script alone, as at install time: no path that pytest adds."""
    code = "import sys; sys.path.insert(0, sys.argv[1]); import port_search\nfor h in sys.argv[2:]: print(port_search.name(bytes.fromhex(h)))"
    done = subprocess.run(["/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable, "-I", "-c", code, str(ROOT / "scripts"),
                           b'{"hello": "world"}'.hex(), JSON.hex(), ASTERIX.hex(), COT.hex()], capture_output=True, text=True, timeout=60)
    assert done.stdout.split() == ["unknown", "json", "asterix", "cot"], done.stderr


def test_a_flood_does_not_fill_the_screen(monkeypatch, capsys):
    import data_ports
    monkeypatch.setattr(data_ports, "heard", lambda seconds: [row(20000 + n, samples=[UNKNOWN], count=1) for n in range(500)] + [row(50011)])
    monkeypatch.setattr(data_ports, "udp_is_free", lambda port: True)
    monkeypatch.setattr(data_ports, "find", lambda ours: "")
    data_ports.propose(1, {})
    said = capsys.readouterr().err
    assert len(said.splitlines()) <= 33 and "50011" in said and "471 more ports" in said
