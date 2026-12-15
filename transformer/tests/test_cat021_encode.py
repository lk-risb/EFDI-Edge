"""CAT-021 encoder: what we encode, our own decoder reads back."""

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/protocols"):
    sys.path.insert(0, os.fspath(ROOT / sub))

from protocols.vendors.asterix.cat import _cat21_decode_cat021_record, encode_cat021, encode_cat021_record  # noqa: E402

TRACK = {"lat_deg": 54.687157, "lon_deg": 25.279652, "tod_s": 50000.25, "icao24": "4ca7b1", "callsign": "RYR123", "squawk": "2000", "track_num": 77,
         "alt_baro_ft": 36000.0, "alt_geom_ft": 36100.0, "speed_ms": 230.0, "heading_deg": 271.5, "sac": 7, "sic": 9}


def roundtrip(track, **kw):
    record = encode_cat021_record(track, **kw)
    out, pos = _cat21_decode_cat021_record(record, 0)
    assert pos == len(record), "the decoder must consume the whole record"
    return out


def test_roundtrip_of_the_common_items():
    out = roundtrip(TRACK)
    assert (out["sac"], out["sic"], out["track_num"], out["icao24"], out["callsign"], out["squawk"]) == (7, 9, 77, "4ca7b1", "RYR123", "2000")
    assert abs(out["lat_deg"] - TRACK["lat_deg"]) < 1e-6 and abs(out["lon_deg"] - TRACK["lon_deg"]) < 1e-6
    assert out["alt_baro_ft"] == 36000 and abs(out["alt_geom_ft"] - 36100) <= 6.25
    assert abs(out["speed_ms"] - 230.0) < 0.2 and abs(out["heading_deg"] - 271.5) < 0.01
    assert abs(out["position_reception_time_s"] - 50000.25) < 1 / 128


def test_flags_and_optional_items():
    out = roundtrip({**TRACK, "on_ground": True, "simulated": True, "test_target": True})
    assert out["on_ground"] and out["simulated"] and out["test_target"]
    out = roundtrip({"lat_deg": -33.0, "lon_deg": -70.5, "tod_s": 1.0}, sac=1, sic=2)
    assert abs(out["lat_deg"] + 33.0) < 1e-6 and abs(out["lon_deg"] + 70.5) < 1e-6 and "callsign" not in out


def test_bad_tracks_are_refused_and_the_data_block_header_is_right():
    for bad in ({}, {"lat_deg": 95, "lon_deg": 0}, {"lat_deg": 1, "lon_deg": 1, "track_num": 5000}, {"lat_deg": 1, "lon_deg": 1, "icao24": "zzzzzz"}, {**TRACK, "sac": 999}):
        assert encode_cat021_record(bad) is None
    block = encode_cat021([TRACK, {}, {**TRACK, "track_num": 78}])
    assert block[0] == 21 and int.from_bytes(block[1:3], "big") == len(block)
    pos, seen = 3, []
    while pos < len(block):
        out, pos = _cat21_decode_cat021_record(block, pos)
        seen.append(out["track_num"])
    assert seen == [77, 78]
