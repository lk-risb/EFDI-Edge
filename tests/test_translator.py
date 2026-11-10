"""translator/: the protocol module is pure, the route table (data) decides keys and checks; the engine's process() needs no Zenoh."""
import json
import os
import sys

for _sub in ("compose", "compose/control", "compose/protocols", "compose/protocols/vendors/random", "compose/generated", "compose/generated/protocols"):
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", _sub))

from translator import engine, fabric  # noqa: E402,F401  (fabric puts the protocol folders on the path)
from protocols.vendors.random import generic_json  # noqa: E402

ROOT = "XX/ORG/partner-pl"
RAW = ROOT + "/raw/ingest/pl/x/json"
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
    out = engine.process(route, RAW, MSG, ROOT, {"twin": lambda r: False, "echo": lambda r: False, "ghost": lambda r: False})
    (topic, record), = out
    assert topic.startswith(ROOT + "/") and "/ingest/" in topic and topic.count("{") == 0
    assert "_entity" not in record


def test_a_stage_can_drop_a_track():
    route = engine.load_routes()["generic_json"]
    drop = lambda r: True  # noqa: E731
    assert engine.process(route, RAW, MSG, ROOT, {"twin": drop, "echo": drop, "ghost": drop}) == []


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
    assert engine.origin_of({"origin": "segment", "origin_after": "{root}/raw/ingest/"}, "R/raw/ingest/pl/x/y", "R") == "pl"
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
    runner.on_sample(_Sample("R/raw/ingest/pl/x", feature))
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
    monkeypatch.setenv("SAPIENT_HOST", "10.0.0.1")
    assert engine.source_kind(route) == "tcp_connect"
    monkeypatch.setenv("SAPIENT_LISTEN_PORT", "7001")
    assert engine.source_kind(route) == "tcp_listen"
    assert engine.peer_allowed("127.0.0.1", []) and not engine.peer_allowed("10.0.0.9", []) and engine.peer_allowed("10.0.0.9", ["10.0.0.0/24"])
