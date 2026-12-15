"""Socket sources (engine.TcpSource): a listener serves every allowed sensor at the same time, turns away connections over its limit, and
names a sensor by its allow-list entry (`name=address`), so records carry that name and not an address."""
import json
import socket
import threading
import time

from translator import direct, engine
from translator.c2 import IO, Fanout


class Sink:
    name = "sink"

    def __init__(self) -> None:
        self.records: list[dict] = []

    def offer(self, topic: str, record: dict) -> None:
        self.records.append(record)

    def has(self, text: str) -> bool:
        return any(text in str(record.get("uid")) for record in list(self.records))


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for(check, timeout: float = 5.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


def track(uid: str) -> bytes:
    return json.dumps({"id": uid, "lat": 54.1, "lon": 25.2, "dimension": "land", "affiliation": "hostile"}).encode()


def listener(sink: Sink, kind: str = "tcp_listen") -> tuple[engine.TcpSource, int]:
    port = free_port()
    name, route, kind = direct.socket_route(engine.load_routes(), "generic_json@{}:{}".format(kind, port))
    source = engine.TcpSource(Fanout([sink], "R"), name, dict(route, stages=[]), "R", IO, kind)   # stages: the gateway's need Zenoh
    threading.Thread(target=source.run, daemon=True).start()
    if kind == "tcp_listen":
        assert wait_for(lambda: _probe(port, sink)), "the listener never served a probe"
        assert wait_for(lambda: source.peers == 0), "the probe connection was never released"
    else:
        time.sleep(0.3)
    return source, port


def _probe(port: int, sink: Sink) -> bool:
    """One connection that is accepted and served (its record arrives) and then closed, so a test starts with the listener idle."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1) as sock:
            sock.sendall(track("PROBE"))
            return wait_for(lambda: sink.has("PROBE"), 2)
    except OSError:
        return False


def _connects(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return True
    except OSError:
        return False


def test_a_second_sensor_is_served_while_the_first_stays_connected():
    sink = Sink()
    _, port = listener(sink)
    first = socket.create_connection(("127.0.0.1", port), timeout=5)
    second = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        first.sendall(track("A1"))
        assert wait_for(lambda: sink.has("A1"))
        second.sendall(track("B1"))
        assert wait_for(lambda: sink.has("B1")), "the second sensor waited for the first one to hang up"
        first.sendall(track("A2"))
        assert wait_for(lambda: sink.has("A2"))
    finally:
        first.close()
        second.close()


def test_connections_over_the_limit_are_turned_away(monkeypatch):
    monkeypatch.setattr(engine.TcpSource, "MAX_PEERS", 1)
    sink = Sink()
    source, port = listener(sink)
    first = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        first.sendall(track("A1"))
        assert wait_for(lambda: sink.has("A1"))
        with socket.create_connection(("127.0.0.1", port), timeout=5) as extra:
            assert extra.recv(16) == b""                     # closed at once: one sensor is the limit here
        first.sendall(track("A2"))
        assert wait_for(lambda: sink.has("A2"))              # the connected sensor is not disturbed
    finally:
        first.close()
    assert wait_for(lambda: source.peers == 0)


def test_an_allow_list_entry_can_name_the_sensor():
    rules = ["watchdog-1=192.0.2.10", "units=198.51.100.0/24", "192.0.2.20"]
    assert engine.peer_allowed("192.0.2.10", rules) and engine.peer_allowed("198.51.100.7", rules) and engine.peer_allowed("192.0.2.20", rules)
    assert not engine.peer_allowed("192.0.2.11", rules)
    assert engine.peer_name("192.0.2.10", rules) == "watchdog-1"
    assert engine.peer_name("198.51.100.7", rules) == "units"
    assert engine.peer_name("192.0.2.20", rules) == "192.0.2.20"   # an entry without a name keeps the address
    assert engine.peer_name("127.0.0.1", []) == "127.0.0.1"


def test_the_named_sensor_reaches_the_protocol_as_its_origin(monkeypatch):
    seen = []
    real = engine.process

    def spy(route, key, data, root, stages, protocol=None, **kwargs):
        seen.append(key)
        return real(route, key, data, root, stages, protocol, **kwargs)

    monkeypatch.setattr(engine, "process", spy)
    monkeypatch.setenv("DIRECT_ALLOW_PEERS", "sensor-a=127.0.0.1")
    sink = Sink()
    _, port = listener(sink)
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(track("N1"))
        assert wait_for(lambda: sink.has("N1"))
    assert "sensor-a" in seen and "127.0.0.1" not in seen


COT = ('<event version="2.0" uid="{uid}" type="a-h-A-M-F-Q" time="2026-12-15T08:00:00Z" start="2026-12-15T08:00:00Z" '
       'stale="2099-01-01T00:00:00Z" how="m-g"><point lat="54.6" lon="25.2" hae="120" ce="30" le="20"/><detail/></event>')


def test_cot_from_a_named_sensor_arrives_over_tcp_with_its_name(monkeypatch):
    """Route cot-in: closed unless named in COT_ALLOW, events split off the stream (also across reads), uid and _src carry the sensor's name."""
    port = free_port()
    monkeypatch.setenv("COT_TCP_PORT", str(port))
    monkeypatch.setenv("COT_ALLOW", "sensor-a=127.0.0.1")
    route = direct.without_raw_views(engine.load_routes()["cot-in"])
    assert engine.source_kind(route) == "tcp_listen"
    sink = Sink()
    source = engine.TcpSource(Fanout([sink], "R"), "cot-in", dict(route, stages=[]), "R", IO, "tcp_listen")
    threading.Thread(target=source.run, daemon=True).start()
    assert wait_for(lambda: _connects(port))
    both = ('<?xml version="1.0"?>' + COT.format(uid="D1") + COT.format(uid="D2")).encode()
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(both[:-20])                                         # the second event arrives in two reads
        assert wait_for(lambda: sink.has("sensor-a-D1"))
        sock.sendall(both[-20:])
        assert wait_for(lambda: sink.has("sensor-a-D2"))
    record = next(r for r in sink.records if r["uid"] == "sensor-a-D1")
    assert record["_src"] == "cot:sensor-a" and "127.0.0.1" not in json.dumps(record)


def test_listeners_that_carry_c2_tracks_are_never_open():
    """Link 16, SAPIENT and CoT listeners read allow-listed senders only (loopback until the list is set): an open one would let anyone who
    reaches the port put tracks into TAK and SitaWare."""
    routes = engine.load_routes()
    for name in ("stanag5516", "sapient", "cot-in"):
        for kind, spec in routes[name].get("sources", {}).items():
            if kind != "tcp_connect":
                assert not spec.get("open"), "{} {} is open".format(name, kind)
