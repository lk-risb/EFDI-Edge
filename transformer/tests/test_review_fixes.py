"""Failures found by the review of 2026-12-22 in the fusion library, the engine and direct mode. Each test failed before the fix."""

import socket
import ssl
import subprocess
import threading
import time
import types
import urllib.request

import pytest

from translator import checks, engine
from translator import c2
from protocols.vendors.random import radar_privacy
from translator.fusion.track_merge import About, DeclaredLinks, HeldBack, Settings, TrackMerge, TwinIndex, _address


def track(uid, **fields):
    return dict({"uid": uid, "lat_deg": 54.7, "lon_deg": 25.3}, **fields)


# ---- names never fold a drone, a hostile or another feed's target away

def hidden(*reports):
    twins, out = TwinIndex(), set()
    for step, (record, about) in enumerate(reports):
        out |= set(twins.observe(record, 100.0 + step, about))
    return out


AIR = About(source="a", dimension="air")


@pytest.mark.parametrize("first, second", [
    # two systems' first target, one of them a drone
    ((track("INGEST-radarA/track-0001", _src="ingest:radarA", target_type="aircraft", alt_m=1500), AIR),
     (track("INGEST-radarB/track-0001", _src="ingest:radarB", target_type="uav", alt_m=400), AIR)),
    # the same name, one of them a drone
    ((track("a:falcon-ab12", target_type="aircraft"), AIR), (track("b:falcon-ab12", target_type="uav"), About(source="b", dimension="air"))),
    # two drones of one model
    ((track("x-1", label="DJI Mavic 3", target_type="uav"), AIR), (track("x-2", label="DJI Mavic 3", target_type="uav"), AIR)),
    # a hostile and a friendly of one name
    ((track("a:bravo-0012", affiliation="friendly"), AIR), (track("b:bravo-0012", affiliation="hostile"), About(source="b", dimension="air"))),
    # two objects of one feed
    ((track("feed:mosquito-77", _src="one", callsign="mosquito-77"), AIR), (track("feed:other", _src="one", callsign="mosquito-77"), AIR)),
])
def test_two_objects_with_a_similar_name_stay_two(first, second):
    assert hidden(first, second) == set() and hidden(second, first) == set()


def test_one_object_named_by_two_feeds_is_still_one():
    assert hidden((track("minerva:deltaquad-5"), AIR), (track("telemetry:deltaquad-5"), About(source="b", dimension="air"))) == {"telemetry:deltaquad-5"}


@pytest.mark.parametrize("record, about", [
    (track("unit-7", callsign="LOT123", affiliation="hostile"), About(source="x", dimension="land", affiliation="hostile")),
    (track("unit-7", callsign="LOT123"), About(source="x", dimension="land")),
    (track("unit-7", callsign="LOT123", affiliation="hostile"), About(source="x", dimension="air", affiliation="hostile")),
])
def test_an_airliners_callsign_hides_no_unit_and_no_hostile(record, about):
    airliner = (track("a", icao24="4ca123", callsign="LOT123", alt_m=9000), About(source="adsb", dimension="air"))
    assert hidden(airliner, (record, about)) == set()


def test_what_reads_like_an_address():
    assert _address("48A5C6") == _address("STATES:48A5C6") == _address("Entity:aircraft:48a5c6") == "48a5c6"
    assert _address("ICAO:480123") == "480123"
    assert _address("DRONE-123456") is None and _address("480123") is None


def test_a_radar_track_on_a_drone_key_takes_no_airliners_name():
    merge = TrackMerge()
    merge.report({"_kind": "adsb", "icao24": "4ca123", "callsign": "LOT123", "squawk": "4521", "alt_m": 900.0, "lat_deg": 54.7, "lon_deg": 25.3},
                 About(source="adsb", dimension="air"), 100.0)
    radar = {"_kind": "radar", "sac": 1, "sic": 1, "uid": "1-1-7", "squawk": "4521", "alt_m": 900.0, "lat_deg": 54.7, "lon_deg": 25.3}
    assert merge.report(dict(radar), About(source="r", dimension="air", uav=True), 101.0).track.get("callsign") is None
    assert merge.report(dict(radar), About(source="r", dimension="air"), 101.0).track["callsign"] == "LOT123"


# ---- memory

def test_what_ran_out_is_forgotten():
    held = HeldBack()
    links = DeclaredLinks(Settings())
    ghosts = checks.GhostFilter()
    for n in range(500):
        held.hold("u{}".format(n), {"keeper": "k{}".format(n), "source": "s"}, now=n * 100.0)
        links.observe("t{}".format(n), {"icao24": "{:06x}".format(n + 0xA00000)}, {"peer": False, "keyed": True}, "s", n * 1000.0)
    assert len(held._until) < 5 and len(held._also) < 5 and len(links._rows) < 5
    ghosts._seen = {"C:{}".format(n): {n: 0.0} for n in range(20001)}
    ghosts.is_ghost("4ca123", "LOT1", now=100000.0)
    assert len(ghosts._seen) == 1


# ---- direct mode

class Sink:
    name = "sink"

    def __init__(self):
        self.seen = []

    def offer(self, topic, record):
        self.seen.append(record)


def test_a_moving_radar_target_keeps_one_marker_in_direct_mode():
    from layers.vendors.tak.tak_layer import _uid
    sink = Sink()
    out = c2.Fanout([sink], "direct")
    for step in range(3):
        c2.publish_dual(out, "direct/air/001-002/fused/unknown/aircraft",
                        {"sac": 1, "sic": 2, "track_num": 5, "lat_deg": 54.7 + step / 1000, "lon_deg": 25.3, "_ts": 1000.0 + step * 5})
    c2.publish_dual(out, "direct/air/001-002/fused/unknown/aircraft", {"sac": 1, "sic": 2, "track_num": 6, "lat_deg": 54.7, "lon_deg": 25.3, "_ts": 1010.0})
    assert len({_uid(r) for r in sink.seen[:3]}) == 1 and len({_uid(r) for r in sink.seen}) == 2


def test_a_delete_passes_the_merge():
    sink = Sink()
    out = c2.Fanout([sink], "direct", merge=c2.Merged())
    out.deliver("direct/air/x/unknown/aircraft", {"uid": "u2", "_delete": True})
    assert sink.seen[-1]["_delete"] is True


# ---- engine

def test_a_broken_stream_on_one_key_leaves_the_others_working():
    seen = []

    class Protocol:
        @staticmethod
        def split_frames(buffer):
            frames = []
            while buffer and len(buffer) > buffer[0]:
                frames.append(bytes(buffer[1:buffer[0] + 1]))
                del buffer[:buffer[0] + 1]
            return frames

        @staticmethod
        def decode(data, origin):
            seen.append((origin, data))
            return []

    runner = engine.RouteRunner.__new__(engine.RouteRunner)
    runner.lock, runner.buffers, runner.protocol, runner.decoder = threading.Lock(), {}, Protocol, Protocol
    runner.route, runner.root, runner.name = {"framing": "stream", "protocol": "x", "output": "{root}/x"}, "root", "x"
    runner.stages, runner.transforms, runner.io, runner.session, runner.message = {}, {}, {"payload_bytes": lambda s: s.payload}, None, None
    for key, payload in (("a", bytes([200]) + b"x"), ("b", bytes([2]) + b"ok")):
        runner.on_sample(types.SimpleNamespace(key_expr=key, payload=payload))
    assert [data for _, data in seen] == [b"ok"]


def test_a_port_in_use_is_an_error_at_start(monkeypatch):
    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    taken.listen(1)
    route = {"protocol": "protocols.vendors.random.generic_json", "output": "{root}/x", "sources": {"tcp_listen": {"port": taken.getsockname()[1]}}}
    source = engine.TcpSource(None, "x", route, "root", c2.IO, "tcp_listen")
    with pytest.raises(OSError):
        source.open()
    taken.close()


def test_a_source_that_ends_ends_the_program():
    script = "from translator import engine; import time; engine.worker(lambda: 1 / 0, 'x'); time.sleep(20); print('still here')"
    import pathlib
    import sys
    root = pathlib.Path(engine.__file__).resolve().parent
    done = subprocess.run([sys.executable, "-c", script], text=True, capture_output=True, timeout=15,
                          env={"PYTHONPATH": "{0}:{0}/control".format(root), "PATH": "/usr/bin:/bin"})
    assert done.returncode == 1 and "ZeroDivisionError" in done.stderr and "still here" not in done.stdout


def test_a_silent_client_does_not_stop_the_tls_feed(tmp_path):
    from translator.c2.sitaware import NvgSink
    cert, key = str(tmp_path / "c.pem"), str(tmp_path / "k.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", key, "-out", cert, "-days", "2",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    sink = NvgSink(port=free, allow_anonymous=True, tls_cert=cert, tls_key=key)
    silent = socket.create_connection(("127.0.0.1", sink.port))
    try:
        time.sleep(0.2)
        context = ssl.create_default_context(cafile=cert)
        with urllib.request.urlopen("https://127.0.0.1:{}/nvg".format(sink.port), context=context, timeout=5) as answer:
            assert answer.status == 200
    finally:
        silent.close()
        sink.close()


# ---- files

def test_radar_files_never_default_to_tmp(monkeypatch, tmp_path):
    monkeypatch.delenv("POD_STATE_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert radar_privacy.radar_dir().startswith(str(tmp_path)) and not radar_privacy.radar_dir().startswith("/tmp/integrations")


def test_an_unwritable_state_directory_does_not_end_the_connection(monkeypatch, tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("")
    monkeypatch.setenv("POD_STATE_DIR", str(blocked))
    radar_privacy._cache.clear()
    radar_privacy.record_site(1, 2, 54.0, 25.0)          # says so, raises nothing
    radar_privacy._cache.clear()
