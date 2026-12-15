"""CAT-010 encoder: what we encode, our own decoder reads back."""

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/protocols"):
    sys.path.insert(0, os.fspath(ROOT / sub))

from protocols.vendors.asterix.cat import _cat10_decode_cat010_record, encode_cat010, encode_cat010_record  # noqa: E402

TRACK = {"lat_deg": 54.687157, "lon_deg": 25.279652, "tod_s": 50000.25, "icao24": "4ca7b1", "callsign": "RYR123", "squawk": "2000", "track_num": 77,
         "alt_baro_ft": 3600.0, "speed_ms": 30.0, "heading_deg": 90.0, "sac": 7, "sic": 9}


def roundtrip(track, **kw):
    record = encode_cat010_record(track, **kw)
    out, pos = _cat10_decode_cat010_record(record, 0)
    assert pos == len(record), "the decoder must consume the whole record"
    return out


def test_roundtrip_of_the_common_items():
    out = roundtrip(TRACK)
    assert (out["sac"], out["sic"], out["track_num"], out["squawk"], out["callsign"]) == (7, 9, 77, "2000", "RYR123")
    assert abs(out["lat_deg"] - TRACK["lat_deg"]) < 1e-5 and abs(out["lon_deg"] - TRACK["lon_deg"]) < 1e-5
    assert abs(out["tod_s"] - 50000.25) < 1 / 128
    assert abs(out["speed_ms"] - 30.0) < 0.3
    assert out["icao24"] == "4ca7b1" and out["msg_type"] == "target_report" and abs(out["flight_level"] - 36.0) < 0.01


def test_optional_items_may_be_missing_and_bad_tracks_are_refused():
    out = roundtrip({"lat_deg": -33.0, "lon_deg": -70.5, "tod_s": 1.0}, sac=1, sic=2)
    assert abs(out["lat_deg"] + 33.0) < 1e-5 and abs(out["lon_deg"] + 70.5) < 1e-5
    for bad in ({}, {"lat_deg": 95, "lon_deg": 0}, {**TRACK, "track_num": 40000}, {**TRACK, "sac": 999}, {**TRACK, "lon_deg": float("nan")}):
        assert encode_cat010_record(bad) is None
    block = encode_cat010([TRACK, {}, {**TRACK, "track_num": 78}])
    assert block[0] == 10 and int.from_bytes(block[1:3], "big") == len(block)
    pos, seen = 3, []
    while pos < len(block):
        out, pos = _cat10_decode_cat010_record(block, pos)
        seen.append(out["track_num"])
    assert seen == [77, 78]
