"""translator/: the protocol module is pure, the route table (data) decides keys and checks; the engine's process() needs no Zenoh."""
import json
import os
import sys

for _sub in ("compose", "compose/control", "compose/protocols", "compose/protocols/vendors/random", "compose/generated", "compose/generated/protocols"):
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", _sub))

from translator import engine, fabric  # noqa: E402,F401  (fabric puts the protocol folders on the path)
from protocols.vendors.random import generic_json  # noqa: E402

ROOT = "NAT/ORG/partner-ally"
RAW = ROOT + "/raw/ingest/ally/x/json"
MSG = json.dumps({"id": "a1", "lat": 54.7, "lon": 25.3, "type": "drone"}).encode()


def test_the_protocol_module_has_no_zenoh_and_no_keys():
    src = open(generic_json.__file__, encoding="utf-8").read()
    for forbidden in ("open_session", "subscribe(", "publish_dual", "TOPIC_ROOT", "INPUT_TOPIC"):
        assert forbidden not in src
    assert generic_json.encode is generic_json.to_payload


def test_decode_matches_normalize():
    (record, hints), = generic_json.decode(MSG, "o")
    expected, dimension, slot = generic_json.normalize(json.loads(MSG), "o")
    assert hints == {"dimension": dimension, "slot": slot}
    assert {k: v for k, v in record.items() if k != "_ts"} == {k: v for k, v in expected.items() if k != "_ts"}
    assert generic_json.decode(b"not json", "o") == [] and generic_json.decode(b'{"no": "position"}', "o") == []


def test_the_route_decides_the_output_key_and_origin():
    route = engine.load_routes()["generic_json"]
    out = engine.process(route, RAW, MSG, ROOT, {"twin": lambda r: False, "echo": lambda r: False, "ghost": lambda r: False},
                         transforms=engine.make_transforms(route["transforms"], ROOT, None))
    (topic, record), = out
    assert topic.startswith(ROOT + "/") and "/ingest/" in topic and topic.count("{") == 0
    assert "_entity" not in record


def test_a_stage_can_drop_a_track():
    route = engine.load_routes()["generic_json"]
    drop = lambda r: True  # noqa: E731
    assert engine.process(route, RAW, MSG, ROOT, {"twin": drop, "echo": drop, "ghost": drop}, transforms=engine.make_transforms(route["transforms"], ROOT, None)) == []


import importlib  # noqa: E402

import pytest  # noqa: E402

ROUTES = engine.load_routes()


@pytest.mark.parametrize("name", sorted(ROUTES))
def test_every_routed_protocol_is_pure_and_has_decode(name):
    """The I/O lives in translator/ only: a protocol file never opens a session, subscribes, publishes or names a topic root."""
    module = importlib.import_module(ROUTES[name]["protocol"])
    src = open(module.__file__, encoding="utf-8").read()
    for forbidden in ("open_session", "subscribe(", "publish_dual", "TOPIC_ROOT", "INPUT_TOPIC", "OUTPUT_TOPIC", "import zenoh", "from gateway", "import socket", "namespace_prefix"):
        assert forbidden not in src, "{} in {}".format(forbidden, module.__file__)
    assert callable(getattr(module, "decode", None)) or callable(getattr(module, "new_decoder", None))
    keys = [o["key"] for o in ROUTES[name]["outputs"].values() if "key" in o] if "outputs" in ROUTES[name] else [ROUTES[name]["output"]]
    assert "{root}" in ROUTES[name]["input"] and all(key.startswith("{root}/") for key in keys)


def test_origin_modes():
    assert engine.origin_of({"origin": "segment", "origin_after": "{root}/raw/ingest/"}, "R/raw/ingest/ally/x/y", "R") == "ally"
    assert engine.origin_of({"origin": "rest", "origin_after": "{root}/raw/mqtt/"}, "R/raw/mqtt/a/b", "R") == "a/b"
    assert engine.origin_of({"origin": "rest", "origin_after": "{root}/raw/mqtt/"}, "other/a", "R") == ""
    assert engine.origin_of({"origin": "key"}, "R/raw/cap/x", "R") == "R/raw/cap/x"


def test_fixed_output_routes_and_the_cap_stage():
    out = engine.process(ROUTES["sensor-health"], "R/raw/health/x", b'[{"nope": 1}]', "R", {})
    assert out == []
    stages, subs = fabric.make_stages(["cap_inactive"], "R", None, None)
    assert subs == [] and stages["cap_inactive"]({"cap_active": False}) and not stages["cap_inactive"]({"cap_active": True})


class _Sub:
    def __init__(self, log, what):
        self.log, self.what = log, what

    def undeclare(self):
        self.log.append(("undeclare", self.what))


class _Sample:
    def __init__(self, key, payload):
        self.key_expr, self.payload = key, payload


def test_a_route_runner_publishes_what_arrives_and_closes_cleanly():
    log, published = [], []
    io = {"subscribe": lambda session, topic, cb: (log.append(("subscribe", topic)), _Sub(log, topic))[1],
          "publish_dual": lambda session, topic, record, message: published.append(topic),
          "payload_bytes": lambda sample: sample.payload}
    route = dict(ROUTES["geojson"], message="json:JSONDecoder")          # any importable class: no generated protobuf needed here
    runner = engine.RouteRunner(None, "geojson", route, "R", io)
    assert log == [("subscribe", "R/raw/ingest/**")]
    feature = json.dumps({"type": "Feature", "geometry": {"type": "Point", "coordinates": [25.3, 54.7]}, "properties": {"name": "x"}}).encode()
    runner.on_sample(_Sample("R/raw/ingest/ally/x", feature))
    assert published == ["R/land/ingest/unknown/unit"]
    runner.close()
    assert ("undeclare", "R/raw/ingest/**") in log


def test_adding_a_protocol_is_adding_a_folder(tmp_path):
    """The blueprint: a protocol file with decode() and a route file beside it. Nothing in translator/ is edited."""
    folder = tmp_path / "vendors" / "acme"
    folder.mkdir(parents=True)
    (folder / "ping.py").write_text("def decode(data, origin):\n    return [({'uid': data.decode()}, {'domain': 'air'})]\n")
    (folder / "ping.route.json").write_text(json.dumps({"name": "ping", "protocol": "ping", "input": "{root}/raw/ping/**",
                                                         "output": "{root}/{domain}/ping/unit"}))
    routes = engine.load_routes(str(tmp_path))
    assert set(routes) == {"ping"}
    sys.path.insert(0, str(folder))
    try:
        assert engine.process(routes["ping"], "R/raw/ping/x", b"a1", "R", {}) == [("R/air/ping/unit", {"uid": "a1"})]
    finally:
        sys.path.remove(str(folder))


def test_a_check_nobody_has_is_refused():
    with pytest.raises(ValueError):
        fabric.make_stages(["no_such_check"], "R", None, None)


def test_the_source_is_chosen_from_the_environment(monkeypatch):
    route = ROUTES["sapient"]
    for var in ("SAPIENT_LISTEN_PORT", "SAPIENT_HOST"):
        monkeypatch.delenv(var, raising=False)
    assert engine.source_kind(route) == "zenoh"
    monkeypatch.setenv("SAPIENT_HOST", "192.0.2.1")
    assert engine.source_kind(route) == "tcp_connect"
    monkeypatch.setenv("SAPIENT_LISTEN_PORT", "7001")
    assert engine.source_kind(route) == "tcp_listen"
    assert engine.peer_allowed("127.0.0.1", []) and not engine.peer_allowed("192.0.2.9", []) and engine.peer_allowed("192.0.2.9", ["192.0.2.0/24"])


def test_one_protocol_file_can_hold_several_variants_picked_by_the_route(monkeypatch):
    """stanag.py: four routes, one module; the route's `variant` option picks the decoder, which carries its own framing and keepalive."""
    from protocols.vendors.stanag import stanag
    pdu = stanag._5516_encode_jreap([("J3.2", {"track_num": 301, "lat_deg": 54.7, "lon_deg": 25.3, "alt_baro_ft": 1000, "affiliation": "hostile"})], seq=1)
    route = ROUTES["stanag5516"]
    out = engine.process(route, "peer", pdu, "R", {}, engine.new_decoder(route))
    assert [topic for topic, _ in out] == ["R/air/stanag_5516/c2/hostile/aircraft"]
    assert stanag._5516_hints({"affiliation": "unknown"}, "J3.2") == {"domain": "air", "tail": "unknown"}
    assert engine.source_kind(route) == "udp_listen"                     # its default source
    monkeypatch.setenv("STANAG5516_ZENOH_RAW", "1")
    assert engine.source_kind(route) == "zenoh"

    route = ROUTES["stanag4586"]
    monkeypatch.delenv("STANAG4586_PROFILE", raising=False)
    with pytest.raises(ValueError):                                      # the wire profile is an explicit opt-in
        engine.new_decoder(route)
    monkeypatch.setenv("STANAG4586_PROFILE", "legacy_ed3_approx")
    decoder = engine.new_decoder(route)
    frame = stanag._4586_encode_vehicle_state({"lat_deg": 54.7, "lon_deg": 25.3, "alt_m": 300.0}, instance=2)
    buffer = bytearray()
    assert engine.frames_of(route, stanag, buffer, frame[:7], decoder) == []          # stream framing: an incomplete frame waits
    assert engine.frames_of(route, stanag, buffer, frame[7:] + decoder.keepalive(), decoder) == [frame, decoder.keepalive()]
    (topic, record), = engine.process(route, "vsm", frame, "R", {}, decoder)
    assert topic == "R/air/stanag_4586/telemetry/civ/aircraft" and round(record["lat_deg"], 3) == 54.7
    assert engine.process(route, "vsm", decoder.keepalive(), "R", {}, decoder) == []  # a heartbeat is not a track


def test_stanag_4607_and_4609_routes():
    from protocols.vendors.stanag import stanag
    header = {"version": "31", "nationality": "LT", "classification": 5, "class_system": "NA", "packet_code": 0, "exercise_indicator": 0, "platform_id": "EFDI-1", "mission_id": 7, "job_id": 42}
    dwell = {"dwell_index": 3, "dwell_time_s": 12.5, "sensor_lat_deg": 54.9, "sensor_lon_deg": 23.9, "sensor_alt_m": 9000.0}
    packet = stanag._4607_encode_packet(header, dwell, [{"lat_deg": 54.7, "lon_deg": 25.3}])
    if packet is not None:                                               # the fields the encoder insists on are its own test's business
        out = engine.process(ROUTES["stanag4607"], "R/raw/stanag_4607/x", packet, "R", {}, engine.new_decoder(ROUTES["stanag4607"]))
        assert [topic for topic, _ in out] == ["R/land/stanag_4607/gmti/neutral/vehicle"]
    assert engine.process(ROUTES["stanag4607"], "k", b"short", "R", {}, engine.new_decoder(ROUTES["stanag4607"])) == []

    klv = stanag._4609_encode_st0601({"sensor_lat_deg": 54.7, "sensor_lon_deg": 25.3, "sensor_alt_m": 500.0})
    route = ROUTES["stanag4609"]
    (topic, record, spec), = engine.process(route, "R/raw/stanag_4609/cam7", klv, "R", {}, engine.new_decoder(route), specs=True)
    assert topic == "R/air/stanag_4609/camera/unknown/uav" and record["uid"] == "cam7" and spec["native"]["protocol"] == "stanag_4609"
    (_, record), = engine.process(route, "other/key", klv, "R", {}, engine.new_decoder(route))
    assert record["uid"] == "stanag_4609"                                # no source segment in the key: the configured stream name


def test_transforms_native_bytes_json_only_and_block_framing():
    """What a multi-record, policy-bound protocol (ASTERIX) needs from the engine, shown with a toy protocol."""
    class Toy:
        @staticmethod
        def decode(data, origin):
            return [({"uid": chr(b)}, {"event": "track", "native": bytes([b])}) for b in data]

        @staticmethod
        def split_frames(buffer):
            frames = [bytes(buffer[i:i + 2]) for i in range(0, len(buffer) - len(buffer) % 2, 2)]
            del buffer[:len(buffer) - len(buffer) % 2]
            return frames

    route = {"protocol": "toy", "framing": "blocks", "transforms": ["policy"],
             "outputs": {"track": {"key": "{root}/air/toy/unit", "publish": "dual", "native": {"protocol": "toy"}, "wrapper": "sensor", "message": "json:JSONDecoder"}}}

    def policy(record, hints):
        if record["uid"] == "x":
            return None                                                   # dropped
        if record["uid"] == "h":
            return record, dict(hints, native=None, json_only=True)       # hidden: no raw view, JSON only
        return record, hints

    out = engine.process(route, "k", b"ahx", "R", {}, Toy, specs=True, transforms={"policy": policy})
    assert [(t, r["uid"], s.get("_frame"), s.get("json_only", False)) for t, r, s in out] == [("R/air/toy/unit", "a", b"a", False), ("R/air/toy/unit", "h", None, True)]

    published, natives = [], []
    import translator.fabric as fab
    real = fab.publish_native
    fab.publish_native = lambda session, topic, frame, protocol, **kw: natives.append(frame)
    try:
        for topic, record, spec in out:
            engine.publish(None, topic, record, spec, None, lambda session, topic, record, message, **kw: published.append((record["uid"], message.__name__, kw)))
    finally:
        fab.publish_native = real
    assert published == [("a", "JSONDecoder", {"wrapper_field": "sensor"}), ("h", "JSONDecoder", {"wrapper_field": "sensor", "json_only": True})]
    assert natives == [b"a"]                                              # the hidden record's raw view is withheld

    buffer = bytearray()
    assert engine.frames_of(route, Toy, buffer, b"abc", carry=False) == [b"ab"] and engine.frames_of(route, Toy, buffer, b"de", carry=False) == [b"de"]   # a message never spills into the next
    assert engine.frames_of(route, Toy, buffer, b"abc") == [b"ab"] and engine.frames_of(route, Toy, buffer, b"d") == [b"cd"]                              # a byte stream does
    with pytest.raises(ValueError):
        fabric.make_transforms(["no_such_transform"], "R", None)
    from translator import checks
    assert checks.make_transforms(["radar_privacy"], "R", None)["radar_privacy"]({"a": 1}, {}) == ({"a": 1}, {})   # a record no radar measured: unchanged


def test_a_controlled_route_is_not_loaded_when_the_build_is_public(tmp_path, monkeypatch):
    """`distribution: controlled` marks a format whose specification is not public; `public` builds must not load it. Unset loads all; a typo is an error."""
    folder = tmp_path / "vendors" / "x"
    folder.mkdir(parents=True)
    for name, dist in (("open", "public"), ("closed", "controlled")):
        (folder / (name + ".route.json")).write_text(json.dumps({"name": name, "protocol": "p.x", "input": "{root}/raw/x/*", "output": "{root}/x", "distribution": dist}))
    assert set(engine.load_routes(str(tmp_path))) == {"open", "closed"}
    assert set(engine.load_routes(str(tmp_path), max_distribution="public")) == {"open"}
    monkeypatch.setenv("EFDI_MAX_DISTRIBUTION", "public")
    assert set(engine.load_routes(str(tmp_path))) == {"open"}
    monkeypatch.setenv("EFDI_MAX_DISTRIBUTION", "everything")
    with pytest.raises(ValueError):
        engine.load_routes(str(tmp_path))
