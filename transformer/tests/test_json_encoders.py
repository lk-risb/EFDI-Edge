"""generic_json, mqtt_json and geojson writers: what they write, the matching normalize() reads back."""

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/protocols", "compose/protocols/vendors/random"):
    sys.path.insert(0, os.fspath(ROOT / sub))

from protocols.vendors.random import generic_json, geojson, mqtt_json  # noqa: E402

TRACK = {"uid": "drone-7", "callsign": "Raven 7", "lat_deg": 54.687157, "lon_deg": 25.279652, "geo_alt_m": 120.0, "speed_ms": 20.5, "heading_deg": 88.0,
         "affiliation": "hostile", "dimension": "air", "target_type": "uav", "sensor_type": "acoustic", "label": "north post", "_ts": 1793718000.0}


def test_generic_json_roundtrip():
    record, dimension, slot = generic_json.normalize(generic_json.to_payload(TRACK), "origin")
    assert record["uid"] == "INGEST-origin:drone-7" and record["callsign"] == "Raven 7" and abs(record["lat_deg"] - 54.687157) < 1e-6 and abs(record["lon_deg"] - 25.279652) < 1e-6
    assert dimension == "air" and slot == "hostile" and record["target_type"] == "uav"


def test_mqtt_json_roundtrip():
    out = mqtt_json.normalize(mqtt_json.to_payload(TRACK), "sensors/n1", now=1.0)
    assert out["uid"] == "MQTT-sensors_n1:drone-7" and out["_ts"] == 1793718000.0 and out["geo_alt_m"] == 120.0 and out["speed_ms"] == 20.5 and out["heading_deg"] == 88.0
    assert out["sensor_type"] == "acoustic" and out["label"] == "north post" and abs(out["lat_deg"] - 54.687157) < 1e-6


def test_geojson_roundtrip_and_the_feature_is_standard():
    feature = geojson.to_feature(TRACK)
    assert feature["geometry"] == {"type": "Point", "coordinates": [25.279652, 54.687157, 120.0]}
    (out,) = geojson.normalize(feature, "origin")                                 # the Feature itself is the payload: its _id names the object
    assert out["uid"] == "INGEST-origin:drone-7" and abs(out["lat_deg"] - 54.687157) < 1e-6 and abs(out["lon_deg"] - 25.279652) < 1e-6
    (deep,) = geojson.normalize({"_id": "w1", "wrapper": {"deep": [feature]}}, "origin")    # buried in a wrapper: the wrapper's own _id is the name
    assert deep["uid"] == "INGEST-origin:w1" and abs(deep["lat_deg"] - 54.687157) < 1e-6


def test_no_position_gives_nothing():
    for writer in (generic_json.to_payload, mqtt_json.to_payload, geojson.to_feature):
        assert writer({}) is None and writer({"lat_deg": 95.0, "lon_deg": 0}) is None
