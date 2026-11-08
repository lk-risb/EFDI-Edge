"""EDGE_BUFFER_SAMPLES: a subscriber that was not there (or was cut off) gets the last N samples; with 0 the edge keeps nothing."""

import json
import pathlib
import socket
import sys
import time

import pytest

zenoh = pytest.importorskip("zenoh")
import zenoh.ext  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/bridges"):
    sys.path.insert(0, str(ROOT / sub))

import edge_udp_ingress_bridge as bridge  # noqa: E402


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def fabric():
    port = _port()
    router_config = zenoh.Config()
    router_config.insert_json5("mode", '"router"')
    router_config.insert_json5("listen/endpoints", json.dumps([f"tcp/127.0.0.1:{port}"]))
    router_config.insert_json5("scouting/multicast/enabled", "false")
    router = zenoh.open(router_config)

    def client():
        config = zenoh.Config()
        config.insert_json5("mode", '"client"')
        config.insert_json5("connect/endpoints", json.dumps([f"tcp/127.0.0.1:{port}"]))
        return zenoh.open(config)

    sessions = [router]
    yield lambda: sessions.append(client()) or sessions[-1]
    for session in reversed(sessions):
        session.close()


def _late_subscriber(session, key):
    got = []
    zenoh.ext.declare_advanced_subscriber(session, key, lambda s: got.append(bytes(s.payload)),
                                          history=zenoh.ext.HistoryConfig(detect_late_publishers=True, max_samples=50))
    time.sleep(1.5)
    return got


def test_a_late_subscriber_gets_the_last_n_samples_when_buffering_is_on(fabric, monkeypatch):
    monkeypatch.setattr(bridge, "BUFFER_SAMPLES", 5)
    edge = fabric()
    publisher = bridge.declare_publisher(edge, "TEST/raw/udp/ingress", zenoh.CongestionControl.DROP)
    for n in range(8):
        publisher.put(f"d{n}".encode())
    time.sleep(0.5)
    assert _late_subscriber(fabric(), "TEST/raw/udp/ingress") == [b"d3", b"d4", b"d5", b"d6", b"d7"]


def test_without_buffering_nothing_is_kept(fabric, monkeypatch):
    monkeypatch.setattr(bridge, "BUFFER_SAMPLES", 0)
    edge = fabric()
    publisher = bridge.declare_publisher(edge, "TEST/raw/udp/ingress", zenoh.CongestionControl.DROP)
    for n in range(8):
        publisher.put(f"d{n}".encode())
    time.sleep(0.5)
    assert _late_subscriber(fabric(), "TEST/raw/udp/ingress") == []


def test_buffering_is_on_by_default(monkeypatch):
    import importlib
    monkeypatch.delenv("EDGE_BUFFER_SAMPLES", raising=False)
    assert importlib.reload(bridge).BUFFER_SAMPLES == 5000          # a cut link is covered unless someone sets 0
    monkeypatch.setenv("EDGE_BUFFER_SAMPLES", "0")
    assert importlib.reload(bridge).BUFFER_SAMPLES == 0
    monkeypatch.delenv("EDGE_BUFFER_SAMPLES", raising=False)
    importlib.reload(bridge)


def test_a_sample_over_the_size_limit_goes_out_but_is_not_kept(fabric, monkeypatch):
    monkeypatch.setattr(bridge, "BUFFER_SAMPLES", 5)
    monkeypatch.setattr(bridge, "BUFFER_MAX_DATAGRAM", 100)
    edge = fabric()
    live = fabric()
    seen = []
    sub = live.declare_subscriber("TEST/big", lambda s: seen.append(len(bytes(s.payload))))
    time.sleep(1.0)
    publisher = bridge.declare_publisher(edge, "TEST/big", zenoh.CongestionControl.DROP)
    publisher.put(b"s" * 50)
    publisher.put(b"L" * 5000)                    # too big for the cache
    time.sleep(0.8)
    assert sorted(seen) == [50, 5000]            # both reached a live subscriber
    assert _late_subscriber(fabric(), "TEST/big") == [b"s" * 50]      # only the small one was kept for recovery
    publisher.undeclare()
    sub.undeclare()
