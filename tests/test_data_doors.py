"""The ports an edge router takes data from: several UDP ports from the network, and ports inside the machine it runs on."""
import gc
import http.server
import json
import os
import pathlib
import socket
import subprocess
import sys
import threading
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1] / "compose"
sys.path[:0] = [str(ROOT), str(ROOT / "control"), str(ROOT / "bridges")]

import edge_udp_ingress_bridge as bridge  # noqa: E402

DATA_PORTS = ROOT.parent / "scripts" / "data_ports.py"


def free_port(kind=socket.SOCK_DGRAM):
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Session:
    """Stands in for Zenoh: keeps what was published."""

    def __init__(self):
        self.out = []

    def declare_publisher(self, key, **_):
        session = self

        class Publisher:
            def put(self, payload, **_):
                session.out.append((key, bytes(payload)))

            def undeclare(self):
                pass
        return Publisher()

    def keys(self, suffix):
        return [payload for key, payload in self.out if key.endswith(suffix)]

    def close(self):
        pass


def wait_for(check, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def start(monkeypatch, tmp_path):
    """Runs the service in this process with the given settings; returns the stand-in session."""
    stops = []

    def go(mode="standalone", **settings):
        session = Session()
        monkeypatch.setattr(bridge, "open_session", lambda: session)
        monkeypatch.setattr(bridge, "topic_root", lambda: "xx/org/a-edge")
        monkeypatch.setattr(bridge, "BUFFER_SAMPLES", 0)
        monkeypatch.setattr(bridge, "STREAMS_REPORT_S", 0.2)
        monkeypatch.setattr(bridge, "ENROLLED_FILE", str(tmp_path / "counter"))
        monkeypatch.setenv("EDGE_MODE", mode)
        monkeypatch.setenv("PARTNER_NAMESPACE", "a-edge")
        for name in ("UDP_INGRESS_PORT", "EDGE_LOCAL_PORTS", "UDP_INGRESS_ALLOW_SOURCE", "UDP_INGRESS_BIND"):
            monkeypatch.delenv(name, raising=False)
        for name, value in settings.items():
            monkeypatch.setenv(name, value)
        stop = threading.Event()
        thread = threading.Thread(target=bridge.run, args=(bridge.arguments([]), stop), daemon=True)
        thread.start()
        stops.append((stop, thread))
        return session
    yield go
    for stop, thread in stops:
        stop.set()
        thread.join(5)
        assert not thread.is_alive()


def send(port, data, source="127.0.0.1"):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind((source, 0))
        s.sendto(data, ("127.0.0.1", port))


def test_several_network_ports_and_an_inside_port_go_through_one_service_with_one_report(start):
    a, b, inside = free_port(), free_port(), free_port()
    session = start(UDP_INGRESS_BIND="127.0.0.1", UDP_INGRESS_PORT=f"{a},{b}", UDP_INGRESS_ALLOW_SOURCE="127.0.0.0/8", EDGE_LOCAL_PORTS=f"udp:{inside}")
    assert wait_for(lambda: session.keys("/_meta/streams"))
    for port, text in ((a, b"one"), (b, b"two"), (inside, b"three")):
        send(port, text)
    assert wait_for(lambda: len(session.keys("/raw/udp/ingress")) == 3)
    said = {bridge.RawEnvelope.FromString(p).payload for p in session.keys("/raw/udp/ingress")}
    assert said == {b"one", b"two", b"three"}
    session.out.clear()
    assert wait_for(lambda: session.keys("/_meta/streams"))
    report = json.loads(session.keys("/_meta/streams")[-1])
    assert report["port"] == a and report["ports"] == sorted((a, b, inside))


def test_an_inside_port_needs_no_sensor_network_and_is_not_reachable_from_outside(start):
    inside = free_port()
    session = start(UDP_INGRESS_PORT="none", EDGE_LOCAL_PORTS=f"udp:{inside}")
    assert wait_for(lambda: session.keys("/_meta/streams"))
    held = [s.getsockname() for s in gc.get_objects() if isinstance(s, socket.socket) and s.fileno() != -1]      # the service runs in this process
    assert [address for address in held if address[1:2] == (inside,)] == [("127.0.0.1", inside)]


COT = b'<event version="2.0" uid="u1" type="a-f-G" time="2026-01-01T00:00:00Z" start="2026-01-01T00:00:00Z" stale="2036-01-01T00:00:00Z" how="m-g"><point lat="54.5" lon="25.25" hae="0" ce="9" le="9"/></event>'
NVG = b'<nvg xmlns="https://tide.act.nato.int/schemas/2012/10/nvg" version="2.0.0"/>'


@pytest.mark.parametrize("mode,settings,copies", [
    ("standalone", {}, (1, 1, 1)), ("standalone", {"EDGE_TRANSLATE": "1"}, (1, 1, 1)), ("standalone", {"EDGE_TRANSLATE": "0"}, (0, 0, 0)),
    ("gateway", {}, (0, 0, 0)), ("t2", {}, (0, 0, 0)), ("gateway", {"EDGE_TRANSLATE": "1"}, (1, 0, 0)), ("t2", {"EDGE_TRANSLATE": "1"}, (1, 0, 0))])
def test_recognised_data_also_goes_where_this_routers_translator_reads_it(start, monkeypatch, tmp_path, mode, settings, copies):
    """On its own everything recognised. In a stack the gateway reads raw/udp/ingress; it makes no tracks from CoT, so a router that translates makes
    its own from CoT and from nothing else here (NVG and JSON stay with the gateway)."""
    (tmp_path / "counter").write_text("1")      # the gateway has approved this router
    monkeypatch.delenv("EDGE_TRANSLATE", raising=False)
    port = free_port()
    session = start(mode=mode, UDP_INGRESS_PORT="none", EDGE_LOCAL_PORTS=f"udp:{port}", **settings)
    assert wait_for(lambda: session.keys("/_meta/streams"))
    for data in (COT, NVG, b'{"id": 1}', b"unknown"):
        send(port, data)
    assert wait_for(lambda: len(session.keys("/raw/udp/ingress")) == 4)
    assert [session.keys(f"/raw/{kind}/a-edge-{port}") for kind in ("cot", "nvg", "ingest")] == [[data] * n for data, n in zip((COT, NVG, b'{"id": 1}'), copies)]


def test_a_network_port_without_a_sensor_network_is_still_refused(monkeypatch):
    monkeypatch.delenv("UDP_INGRESS_ALLOW_SOURCE", raising=False)
    monkeypatch.setenv("EDGE_LOCAL_PORTS", "udp:50010")
    monkeypatch.setenv("UDP_INGRESS_PORT", "50000")
    with pytest.raises(SystemExit):
        bridge.arguments([])


@pytest.mark.parametrize("name,value", [("UDP_INGRESS_PORT", "50000,0"), ("UDP_INGRESS_PORT", "70000"), ("UDP_INGRESS_PORT", "fifty"), ("EDGE_LOCAL_PORTS", "tcp:5000"),
                                        ("EDGE_LOCAL_PORTS", "udp"), ("EDGE_LOCAL_PORTS", "udp:0")])
def test_a_bad_port_setting_is_an_error(monkeypatch, name, value):
    monkeypatch.setenv("UDP_INGRESS_ALLOW_SOURCE", "10.0.0.0/29")
    monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit):
        bridge.arguments([])


def test_no_port_at_all_is_an_error(monkeypatch):
    monkeypatch.setenv("UDP_INGRESS_PORT", "none")
    monkeypatch.delenv("EDGE_LOCAL_PORTS", raising=False)
    with pytest.raises(SystemExit):
        bridge.arguments([])


def test_a_port_held_by_another_program_does_not_stop_the_others_and_is_taken_when_free(start):
    good, held = free_port(), free_port()
    other = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)      # as many programs do: two such sockets on one port, and the data goes to only one
    other.bind(("127.0.0.1", held))
    session = start(UDP_INGRESS_PORT="none", EDGE_LOCAL_PORTS=f"udp:{good},udp:{held}")
    assert wait_for(lambda: session.keys("/_meta/streams"))
    send(good, b"works")
    assert wait_for(lambda: len(session.keys("/raw/udp/ingress")) == 1)
    assert json.loads(session.keys("/_meta/streams")[-1])["ports"] == [good]
    send(held, b"theirs")
    other.settimeout(2)
    assert other.recvfrom(100)[0] == b"theirs"
    other.close()
    assert wait_for(lambda: json.loads(session.keys("/_meta/streams")[-1])["ports"] == sorted((good, held)))
    send(held, b"ours now")
    assert wait_for(lambda: len(session.keys("/raw/udp/ingress")) == 2)


# ── The gate: with a gateway, nothing leaves before its first signed command; on its own there is nobody to wait for ──

@pytest.mark.parametrize("mode,open_now", [("standalone", True), ("gateway", False), ("", False)])
def test_only_a_router_on_its_own_sends_without_a_gateway(monkeypatch, mode, open_now):
    monkeypatch.setenv("EDGE_MODE", mode)
    assert bridge.EnrollGate(path="/nonexistent").is_open() is open_now
    monkeypatch.delenv("EDGE_MODE")
    assert not bridge.EnrollGate(path="/nonexistent").is_open()        # a router installed before the setting existed


# ── AARTOS on the same machine: an HTTP server that is read, not a port to listen on ──

class Aartos(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    stream_works = True
    sample = {"data": {"trackings": [], "antennas": []}}
    stream = ({"n": 0}, {"n": 1}, {"n": 2})

    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path.startswith("/stream"):
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            if self.stream_works:
                for message in self.stream:
                    body = json.dumps(message).encode() + b"\x1e"
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(body), body))
                    self.wfile.flush()
            self.server.hold.wait(20)                # the connection stays open and nothing more comes
            return
        body = json.dumps({"/sample": self.sample, "/healthstatus": {"state": 5}, "/info": {"title": "x"}}.get(self.path, {})).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def aartos():
    servers = []

    def serve(**attributes):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), type("Handler", (Aartos,), attributes))
        server.daemon_threads = True
        server.hold = threading.Event()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server.server_address[1]
    yield serve
    for server in servers:
        server.hold.set()
        server.shutdown()
        server.server_close()


def test_a_few_small_samples_arrive_at_once(start, aartos):
    """The reader once waited for 64 KiB before it gave anything on: a system with a few drones a minute looked dead."""
    port = aartos()
    session = start(UDP_INGRESS_PORT="none", EDGE_LOCAL_PORTS=f"aartos:{port}")
    assert wait_for(lambda: len(session.keys(f"/raw/aartos/a-edge-{port}")) == 3, 3)
    assert json.loads(session.keys(f"/raw/aartos/a-edge-{port}")[0]) == {"n": 0}
    assert wait_for(lambda: any('"aartos"' in p.decode() for p in session.keys("/_meta/streams")))


def test_a_stream_that_never_speaks_is_replaced_by_asking_for_samples(start, aartos, monkeypatch):
    monkeypatch.setattr(bridge, "PULL_QUIET_S", 0.5)
    port = aartos(stream_works=False)
    session = start(UDP_INGRESS_PORT="none", EDGE_LOCAL_PORTS=f"aartos:{port}")
    assert wait_for(lambda: session.keys(f"/raw/aartos/a-edge-{port}"))


def test_a_stream_that_falls_quiet_is_opened_again_at_once(start, aartos, monkeypatch):
    """A pause between drones is not an error: waiting ten seconds after it lost what came in them."""
    monkeypatch.setattr(bridge, "PULL_QUIET_S", 0.5)
    port = aartos()
    session = start(UDP_INGRESS_PORT="none", EDGE_LOCAL_PORTS=f"aartos:{port}")
    assert wait_for(lambda: len(session.keys(f"/raw/aartos/a-edge-{port}")) >= 6, 4)       # three from each connection


def test_the_gate_holds_samples_back_too(start, aartos):
    port = aartos()
    session = start(mode="gateway", UDP_INGRESS_PORT="none", EDGE_LOCAL_PORTS=f"aartos:{port}")
    assert wait_for(lambda: json.loads((session.keys("/_meta/streams") or [b'{"dropped_unenrolled": 0}'])[-1])["dropped_unenrolled"] == 3)
    assert not session.keys(f"/raw/aartos/a-edge-{port}")


# ── scripts/data_ports.py: what the installer asks before it writes a port down ──

def ports(*args):
    done = subprocess.run([sys.executable, str(DATA_PORTS), *args], capture_output=True, text=True, timeout=20)
    return done.returncode, done.stdout.strip(), done.stderr


def test_ports_for_the_network_are_checked():
    a, b = free_port(), free_port()
    assert ports("network", f" {a}, {b} ")[:2] == (0, f"{a},{b}")
    assert ports("network", "none")[:2] == (0, "none")


@pytest.mark.parametrize("port,reason", [("21", "1024"), ("22", "1024"), ("53", "1024"), ("67", "1024"), ("80", "1024"), ("123", "1024"), ("443", "1024"), ("0", "1024"),
                                         ("65536", "65535"), ("7447", "router itself"), ("7448", "router itself"), ("7449", "router itself"), ("51820", "NetBird"),
                                         ("abc", "number"), ("", "number")])
def test_ports_that_belong_to_something_else_are_refused(port, reason):
    for kind in ("network", "local"):
        code, out, said = ports(kind, port)
        assert code == 2 and out == "" and reason in said, (kind, port, said)


def test_the_same_port_twice_is_refused():
    a = free_port()
    assert ports("network", f"{a},{a}")[0] == 2
    assert ports("local", str(a), "--other", f"{a}")[0] == 2


def test_a_free_inside_port_is_listened_on():
    a = free_port()
    code, out, said = ports("local", str(a))
    assert (code, out) == (0, f"udp:{a}") and "listen" in said


def test_an_inside_port_where_aartos_answers_is_read_from(aartos):
    a = aartos()
    code, out, said = ports("local", str(a))
    assert (code, out) == (0, f"aartos:{a}") and "AARTOS" in said


def test_an_inside_port_of_an_unknown_program_is_refused_with_the_reason():
    with socket.socket() as tcp, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        tcp.bind(("127.0.0.1", 0))
        tcp.listen()
        udp.bind(("127.0.0.1", 0))
        code, out, said = ports("local", str(tcp.getsockname()[1]))
        assert code == 2 and not out and "not AARTOS" in said
        for kind in ("local", "network"):
            code, out, said = ports(kind, str(udp.getsockname()[1]))
            assert code == 2 and not out and "already" in said


def test_a_named_program_that_is_not_running_yet_is_accepted_and_our_own_port_is_not_a_conflict():
    a = free_port(socket.SOCK_STREAM)
    assert ports("local", f"aartos:{a}")[:2] == (0, f"aartos:{a}")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as ours:
        ours.bind(("127.0.0.1", 0))
        mine = ours.getsockname()[1]
        assert ports("local", str(mine), "--ours", f"udp:{mine}")[:2] == (0, f"udp:{mine}")
        assert ports("network", str(mine), "--ours", str(mine))[:2] == (0, str(mine))


def lists_no_ports():
    """Wine: its netstat prints an empty table."""
    if sys.platform != "win32":
        return False
    import ctypes
    return hasattr(ctypes.WinDLL("ntdll"), "wine_get_version")


def test_the_usual_port_of_aartos_is_looked_at_even_where_ports_cannot_be_listed(monkeypatch):
    sys.path.insert(0, str(DATA_PORTS.parent))
    import data_ports
    monkeypatch.setattr(data_ports, "served_here", set)
    monkeypatch.setattr(data_ports, "is_aartos", lambda port: port == 54664)
    assert data_ports.find("udp:50020") == "udp:50020,aartos:54664" and data_ports.find("aartos:54664") == "aartos:54664"


@pytest.mark.skipif(lists_no_ports(), reason="Wine lists no ports")
def test_an_aartos_that_runs_here_is_found_without_its_port(aartos):
    a, b = aartos(), aartos()
    code, out, said = ports("find")
    assert code == 0 and {f"aartos:{a}", f"aartos:{b}"} <= set(out.split(",")), said
    code, out, _ = ports("find", "--ours", f"udp:50099,aartos:{a}")
    assert out.split(",")[:2] == ["udp:50099", f"aartos:{a}"] and out.count(str(a)) == 1 and f"aartos:{b}" in out


@pytest.mark.parametrize("text", [
    "Active Connections\n\n  Proto  Local Address          Foreign Address        State\n  TCP    0.0.0.0:54664          0.0.0.0:0              ABH\u00d6REN\n"
    "  TCP    127.0.0.1:50123        127.0.0.1:54664        HERGESTELLT\n  TCP    [::1]:9999             [::]:0                 ABH\u00d6REN\n  UDP    0.0.0.0:5353           *:*\n",
    "Active Internet connections (including servers)\nProto Recv-Q Send-Q  Local Address          Foreign Address        (state)\n"
    "tcp4       0      0  127.0.0.1.54664        *.*                    LISTEN\ntcp4       0      0  127.0.0.1.50123        127.0.0.1.54664        ESTABLISHED\n"
    "tcp6       0      0  ::1.9999               *.*                    LISTEN\nudp4       0      0  *.5353                 *.*\n"], ids=["windows", "macos"])
def test_the_ports_other_systems_list_are_read(text):
    sys.path.insert(0, str(DATA_PORTS.parent))
    import data_ports
    assert data_ports.listening(text) == {54664, 9999}


def test_a_closed_socket_of_macos_has_no_port():
    sys.path.insert(0, str(DATA_PORTS.parent))
    import data_ports
    text = "tcp4       0      0  *.*                    *.*                    CLOSED\ntcp4       0      0  *.9999                 *.*                    LISTEN\n"
    assert data_ports.listening(text) == {9999}


def test_the_list_of_ports_in_use_is_optional():
    """The installer shows it; a machine without the tool that knows it must still install."""
    done = subprocess.run([sys.executable, str(DATA_PORTS), "show"], capture_output=True, text=True, env={"PATH": "/nonexistent"})
    assert done.returncode == 0 and done.stdout == "" and "Traceback" not in done.stderr


# ── The whole way: AARTOS on this machine -> this service -> a real router -> the translator -> a finished track ──

def test_a_drone_of_aartos_on_this_machine_becomes_a_track(aartos, tmp_path):
    zenoh = pytest.importorskip("zenoh")
    pytest.importorskip("grpc_tools")
    drone = {"startTime": 1700000000.0, "data": {"antennas": [], "trackings": [{"trackID": 42, "positionValid": True, "latitude": 54.5, "longitude": 25.25, "alertLevel": "warning"}]}}
    port, router_port = aartos(stream=[drone]), free_port(socket.SOCK_STREAM)
    config = zenoh.Config()
    for key, value in (("mode", "router"), ("listen/endpoints", [f"tcp/127.0.0.1:{router_port}"]), ("scouting/multicast/enabled", False)):
        config.insert_json5(key, json.dumps(value))
    router = zenoh.open(config)
    paths = [ROOT.parent / "transformer", ROOT.parent / "transformer" / "control", ROOT, ROOT / "control", ROOT / "generated", ROOT / "generated" / "protocols"]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(map(str, paths)), "POD_STATE_DIR": str(tmp_path), "PARTNER_NAMESPACE": "a-edge",
           "NAMESPACE_PREFIX": "xx/org", "DATA_NAMESPACE_PREFIX": "xx/org", "ZENOH_LOCAL_ENDPOINT": f"tcp/127.0.0.1:{router_port}", "EDGE_MODE": "standalone",
           "UDP_INGRESS_PORT": "none", "EDGE_LOCAL_PORTS": f"aartos:{port}", "EFDI_STATS_DIR": str(tmp_path / "stats")}
    seen, services = [], []
    heard = router.declare_subscriber("xx/org/a-edge/**", lambda sample: seen.append((str(sample.key_expr), bytes(sample.payload.to_bytes()))))
    try:
        for command in ([ROOT.parent / "transformer" / "main.py", "aartos"], [ROOT / "bridges" / "edge_udp_ingress_bridge.py"]):
            services.append(subprocess.Popen([sys.executable, *map(str, command)], env=env, stdout=open(tmp_path / "log", "a"), stderr=subprocess.STDOUT))
        assert wait_for(lambda: any(key.endswith("/tracks/v1") and b"54.5" in value for key, value in seen), 30), (tmp_path / "log").read_text()[-1500:] + str({k for k, _ in seen})
    finally:
        for service in services:
            service.terminate()
            service.wait(10)
        heard.undeclare()
        router.close()
