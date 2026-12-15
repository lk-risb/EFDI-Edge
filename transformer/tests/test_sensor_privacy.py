"""A JSON sensor's own position stays hidden unless the operator lists its source; the targets it reports are untouched."""
import json
import os
import sys
from pathlib import Path

for _sub in ("compose", "compose/control"):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / _sub))
from translator import engine, fabric  # noqa: E402,F401
from protocols.vendors.random import generic_json, radar_privacy  # noqa: E402


def run(monkeypatch, tmp_path, payload, shown=None):
    monkeypatch.setenv("POD_STATE_DIR", str(tmp_path))
    radar_privacy._cache.clear()
    d = tmp_path / "integrations" / "radar"
    d.mkdir(parents=True, exist_ok=True)
    (d / "visibility.json").write_text(json.dumps({"sources": shown or {}}))
    route = dict(engine.load_routes()["generic_json"], stages=[])
    transforms = engine.make_transforms(route["transforms"], "r", None)
    return engine.process(route, "r/raw/ingest/skyf/feed", json.dumps(payload).encode(), "r", {}, generic_json, transforms=transforms)


def test_a_sensor_position_record_is_dropped_unless_its_source_is_listed(monkeypatch, tmp_path):
    sensor = {"id": "node-17", "type": "acoustic sensor", "lat": 50.1, "lon": 30.2}
    assert run(monkeypatch, tmp_path, sensor) == []
    assert run(monkeypatch, tmp_path, {"id": "n", "kind": "radar", "location": {"latitude": 1, "longitude": 2}}) == []
    assert len(run(monkeypatch, tmp_path, sensor, {"skyf": True})) == 1
    assert run(monkeypatch, tmp_path, sensor, {"skyf": False}) == []


def test_targets_and_unlabelled_records_are_never_withheld(monkeypatch, tmp_path):
    target = {"id": "uav-1", "type": "uav", "lat": 50.1, "lon": 30.2, "range_m": 900, "bearing": 12}
    out = run(monkeypatch, tmp_path, target)
    assert len(out) == 1 and "range_m" not in out[0][1] and "bearing" not in out[0][1]      # only a whitelisted track comes out: no polar field
    assert len(run(monkeypatch, tmp_path, {"id": "x", "lat": 1, "lon": 2})) == 1
    batch = {"system": "skyf", "site": "S1", "tracks": [{"id": "t1", "lat": 50, "lon": 30, "range_m": 100}]}
    out = run(monkeypatch, tmp_path, batch)
    assert len(out) == 1 and "range_m" not in out[0][1]


def test_unreadable_visibility_file_means_hidden(monkeypatch, tmp_path):
    monkeypatch.setenv("POD_STATE_DIR", str(tmp_path))
    radar_privacy._cache.clear()
    assert radar_privacy.show_source("anything") is False


def test_mqtt_sensor_positions_are_hidden_unless_the_feed_is_listed(monkeypatch, tmp_path):
    from protocols.vendors.random import mqtt_json
    monkeypatch.setenv("POD_STATE_DIR", str(tmp_path))
    radar_privacy._cache.clear()
    d = tmp_path / "integrations" / "radar"
    d.mkdir(parents=True, exist_ok=True)
    route = engine.load_routes()["mqtt"]
    transforms = engine.make_transforms(route["transforms"], "r", None)
    msg = json.dumps({"id": "t1", "lat": 54.1, "lon": 24.2, "type": "acoustic sensor"}).encode()
    target = json.dumps({"id": "t2", "lat": 54.1, "lon": 24.2, "type": "drone"}).encode()

    def run(shown):
        (d / "visibility.json").write_text(json.dumps({"sources": shown}))
        radar_privacy._cache.clear()
        return engine.process(route, "r/raw/mqtt/plant7/temp", msg, "r", {}, mqtt_json, transforms=transforms)

    assert run({}) == []                                      # default: hidden
    assert len(run({"mqtt": True})) == 1                      # the whole MQTT feed listed
    assert len(run({"mqtt:plant7": True})) == 1               # or one first topic segment
    assert run({"mqtt:other": True}) == []
    (d / "visibility.json").write_text(json.dumps({"sources": {}}))
    radar_privacy._cache.clear()
    assert len(engine.process(route, "r/raw/mqtt/plant7/temp", target, "r", {}, mqtt_json, transforms=transforms)) == 1   # a target is never withheld


def test_mqtt_sensor_words_are_whole_words_and_read_kind_role_entity_device_and_name():
    from protocols.vendors.random import mqtt_json
    def hint(**extra):
        return mqtt_json.decode(json.dumps(dict({"id": "x", "lat": 54.1, "lon": 24.2}, **extra)).encode(), "plant7/temp")[0][1]
    assert hint(kind="microphone") == {"privacy": "site"}
    assert hint(role="Receiver") == {"privacy": "site"}
    assert hint(entity="station") == {"privacy": "site"}
    assert hint(device={"type": "radar"}) == {"privacy": "site"}
    assert hint(name="RTSA-3") == {"privacy": "site"}               # the name becomes the label
    assert hint(label="radar1") == {"privacy": "site"}
    assert hint(label="Stationary drone") == {} and hint(type="composite aircraft") == {} and hint(type="drone") == {}    # no substring matches
