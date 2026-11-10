"""AARTOS writer: what we write, tracking_to_track reads back."""

import json
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/protocols", "compose/protocols/vendors/random"):
    sys.path.insert(0, os.fspath(ROOT / sub))

from protocols.vendors.aartos import aartos_json as aartos  # noqa: E402

TRACK = {"uid": "aartos-4711", "callsign": "Mavic 3", "lat_deg": 54.687157, "lon_deg": 25.279652, "geo_alt_m": 85.5, "speed_ms": 12.0, "heading_deg": 135.0,
         "aartos_category": "DJI", "aartos_alert_level": "defend", "aartos_probability": 0.9, "aartos_zone_ids": [1, 2]}


def test_roundtrip_of_a_drone_track():
    out = aartos.tracking_to_track(aartos.track_to_tracking(TRACK), 1793718000.0)
    assert out["uid"] == "aartos-4711" and out["callsign"] == "Mavic 3" and out["_entity_kind"] == "uav" and out["_ts"] == 1793718000.0
    assert abs(out["lat_deg"] - 54.687157) < 1e-6 and abs(out["lon_deg"] - 25.279652) < 1e-6 and out["geo_alt_m"] == 85.5
    assert abs(out["speed_ms"] - 12.0) < 0.01 and abs(out["heading_deg"] - 135.0) < 0.01
    assert (out["aartos_category"], out["aartos_alert_level"], out["aartos_probability"], out["aartos_zone_ids"]) == ("DJI", "defend", 0.9, [1, 2])
    assert aartos.hints_for_track(out) == {"event": "track", "domain": "air", "affiliation": "hostile", "entity": "uav"}


def test_an_operator_track_stays_a_unit_and_a_sample_document_carries_the_trackings():
    out = aartos.tracking_to_track(aartos.track_to_tracking({**TRACK, "uid": "aartos-9", "aartos_category": None, "_entity_kind": "unit"}), 1.0)
    assert out["_entity_kind"] == "unit" and out["aartos_category"] == "remote"
    sample = json.loads(aartos.build_sample([TRACK, {}, {**TRACK, "uid": "aartos-4712"}], ref_ts=1793718000.0))
    assert sample["startTime"] == 1793718000.0 and [t["trackID"] for t in sample["data"]["trackings"]] == [4711, 4712] and "antennas" not in sample["data"]
    assert "antennas" in json.loads(aartos.build_sample([TRACK], antennas=[{"antennaID": 1, "latitude": 54.0, "longitude": 25.0}]))["data"]


def test_no_position_gives_nothing():
    assert aartos.track_to_tracking({}) is None and aartos.track_to_tracking({"lat_deg": 95.0, "lon_deg": 0}) is None
