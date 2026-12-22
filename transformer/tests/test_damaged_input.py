"""Damaged input costs the damaged record, never its neighbours. Found by feeding every decoder millions of mutated messages (tools/fuzz.py)."""
import json
import time

import pytest

from translator import engine, fabric  # noqa: F401  (fabric puts the protocol folders on the path)
from protocols.vendors.asterix import cat
from protocols.vendors.random import finite


class _Sample:
    def __init__(self, key, payload):
        self.key_expr, self.payload = key, payload


def test_one_bad_block_in_a_sample_does_not_drop_the_blocks_after_it(monkeypatch, capsys):
    published = []
    io = {"payload_bytes": lambda sample: sample.payload, "publish_dual": lambda *args, **kwargs: None, "subscribe": lambda *args, **kwargs: None}
    runner = engine.RouteRunner.__new__(engine.RouteRunner)
    import threading
    runner.name, runner.route, runner.protocol, runner.root, runner.session = "cat62", engine.load_routes()["cat62"], cat, "R", None
    runner.lock, runner.buffers, runner.io, runner.stages, runner.transforms, runner.message = threading.Lock(), {}, io, {}, {}, None
    runner.decoder = cat.new_decoder({"category": "62"})

    def process(route, key, frame, *args, **kwargs):
        if frame[3] == 0xFF:
            raise ValueError("damaged")
        return [("topic", {"uid": frame[3]}, {})]

    monkeypatch.setattr(engine, "process", process)
    monkeypatch.setattr(engine, "publish", lambda session, topic, record, *args, **kwargs: published.append(record["uid"]))
    runner.on_sample(_Sample("R/raw/asterix/cat62", bytes([62, 0, 4, 1]) + bytes([62, 0, 4, 0xFF]) + bytes([62, 0, 4, 2])))
    assert published == [1, 2] and "damaged" in capsys.readouterr().out


@pytest.mark.parametrize("odd", [5, "x", None, [], True])
def test_one_odd_entry_of_an_aartos_message_does_not_drop_the_drones(odd):
    from protocols.vendors.aartos import aartos_json
    vector = json.load(open(next(__import__("pathlib").Path(__file__).parent.glob("vectors/aartos/tracking-with-*.json"))))
    message = json.loads(vector["input"])
    whole = aartos_json.decode(json.dumps(message).encode(), "host-whole")
    assert whole
    for name in ("trackings", "antennas"):
        damaged = json.loads(vector["input"])
        damaged["data"][name] = [odd, *(damaged["data"].get(name) or [])]
        assert len(aartos_json.decode(json.dumps(damaged).encode(), "host-{}-{}".format(name, odd))) == len(whole)
    for name in ("trackings", "antennas"):
        damaged = json.loads(vector["input"])
        damaged["data"][name] = odd
        aartos_json.decode(json.dumps(damaged).encode(), "host-body")


def test_one_odd_route_of_a_list_does_not_drop_the_others():
    from protocols.vendors.random import mission_route
    good = {"type": "LineString", "coordinates": [[25.0, 54.0], [25.1, 54.1]], "id": "a"}
    for odd in ({"type": {"a": 1}, "coordinates": []}, {"type": "LineString", "coordinates": [[float("nan"), 54.0], [25.1, 54.1]]}, 5):
        assert [record["uid"] for record, _ in mission_route.decode(json.dumps([odd, good]).encode())] == ["ROUTE-a"]


@pytest.mark.parametrize("module", ["mission_route", "sensor_health"])
def test_text_that_is_no_json_is_no_record(module):
    import importlib
    decode = importlib.import_module("protocols.vendors.random." + module).decode
    assert decode(b"{") == [] and decode(b"\xff\xfe") == []


def test_an_endless_count_of_a_camera_is_no_error():
    vector = json.load(open(next(__import__("pathlib").Path(__file__).parent.glob("vectors/camera_sites/detections*.json"))))
    route = engine.load_routes()["camera_sites"]
    protocol = __import__("importlib").import_module(route["protocol"])
    message = json.loads(vector["input"])
    message["data"]["num_detections"] = float("inf")
    assert protocol.decode(json.dumps(message).encode(), vector.get("origin", "x"))


@pytest.mark.parametrize("stamp", [1e300, -5, 2.0 ** 70, "soon", [], 0])
def test_a_time_that_is_none_leaves_the_record_without_one(stamp):
    record = {"uid": "a", "lat_deg": 54.0, "lon_deg": 25.0, "_ts": stamp}
    assert finite.usable(record) and "_ts" not in record


def test_a_real_time_stays():
    now = time.time()
    record = {"uid": "a", "_ts": now}
    assert finite.usable(record) and record["_ts"] == now


@pytest.mark.parametrize("publisher", ["publish_dual", "publish_collection"])
def test_a_record_with_a_nan_inside_is_not_published(publisher, capsys):
    """NaN is no JSON: a strict reader and PostgreSQL refuse the sample. The top level is cleaned before; this is for what lies deeper."""
    zenoh = pytest.importorskip("zenoh")
    from protocols.vendors.random import track_views
    from protocols.vendors.random.proto.normalized_track_pb2 import NormalizedTrack
    puts = []
    session = type("Session", (), {"put": lambda self, key, payload, **more: puts.append((str(key), bytes(payload)))})()
    record = {"uid": "a", "_src": "x", "lat_deg": 54.0, "lon_deg": 25.0, "_ts": time.time(), "geometry": {"type": "LineString", "coordinates": [[25.0, 54.0], [25.1, 54.1]]}}
    getattr(track_views, publisher)(session, "R/land/x/unknown/unit", dict(record), NormalizedTrack, zenoh)
    assert puts and all(b"NaN" not in payload for _, payload in puts)
    del puts[:]
    record["geometry"]["coordinates"][0][0] = float("nan")
    getattr(track_views, publisher)(session, "R/land/x/unknown/unit", record, NormalizedTrack, zenoh)
    assert not [key for key, payload in puts if b"NaN" in payload]


@pytest.mark.parametrize("lat,lon,kept", [(54.0, 25.0, True), (90, 180, True), (-90, -180, True), (0, 25.0, True), (54.0, 0, True), (0, 0, False), (0.0, 0.0, False),
                                          (90.1, 25.0, False), (-91, 25.0, False), (54.0, 180.1, False), (54.0, -181, False),
                                          (float("nan"), 25.0, False), (54.0, float("inf"), False), (None, None, True)])
def test_which_positions_are_real(lat, lon, kept):
    assert finite.usable({"uid": "a", "lat_deg": lat, "lon_deg": lon}) is kept


def test_a_nan_elsewhere_costs_that_field_only():
    record = {"uid": "a", "lat_deg": 54.0, "lon_deg": 25.0, "speed_ms": float("nan"), "alt_m": 100.0}
    assert finite.usable(record) and "speed_ms" not in record and record["alt_m"] == 100.0


@pytest.mark.parametrize("value,number", [(5, 5.0), ("5.5", 5.5), (True, None), (False, None), (None, None), ("x", None), ([], None), (float("inf"), None), ("nan", None), (10 ** 400, None)])
def test_what_counts_as_a_number(value, number):
    assert finite.number(value) == number
