"""CAT-062 encoder: what we encode, our own decoder reads back (the two were written from the same item layouts)."""

import math
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("", "control", "protocols"):
    sys.path.insert(0, os.fspath(ROOT / "compose" / sub if sub else ROOT / "compose"))

from protocols.vendors.asterix.cat import _cat62_decode_cat62_record, encode_cat062, encode_cat062_record  # noqa: E402

TRACK = {"lat_deg": 54.687157, "lon_deg": 25.279652, "tod_s": 43200.5, "speed_ms": 120.0, "heading_deg": 90.0, "squawk": "7000",
         "callsign": "LY-ABC", "track_num": 1234, "geo_alt_m": 3048.0, "vertical_rate_ms": 5.0, "confirmed": True, "sac": 7, "sic": 21}


def roundtrip(track, **kw):
    record = encode_cat062_record(track, **kw)
    out, pos = _cat62_decode_cat62_record(record, 0)
    assert pos == len(record), "the decoder must consume the whole record"
    return out


def test_position_time_velocity_identity_roundtrip():
    out = roundtrip(TRACK)
    assert (out["sac"], out["sic"], out["track_num"]) == (7, 21, 1234)
    assert abs(out["lat_deg"] - TRACK["lat_deg"]) < 1e-5 and abs(out["lon_deg"] - TRACK["lon_deg"]) < 1e-5      # 180/2^25 deg is about 0.6 m
    assert abs(out["tod_s"] - 43200.5) < 1 / 128
    assert abs(out["speed_ms"] - 120.0) < 0.3 and abs(out["heading_deg"] - 90.0) < 0.5
    assert out["squawk"] == "7000" and out["callsign"] == "LY-ABC"
    assert abs(out["calc_geo_alt_ft"] * 0.3048 - 3048.0) < 2 and abs(out["vertical_rate_fpm"] / 60 * 0.3048 - 5.0) < 0.05
    assert out["confirmed"] is True and not out.get("coasting") and not out.get("simulated")


def test_status_bits():
    out = roundtrip({**TRACK, "confirmed": False, "simulated": True, "coasting": True, "_delete": True, "track_begin": True})
    assert out["confirmed"] is False and out["simulated"] and out["coasting"] and out["_delete"] and out["track_begin"]


def test_southern_and_western_positions_and_heading_quadrants():
    out = roundtrip({**TRACK, "lat_deg": -33.85, "lon_deg": -151.2, "heading_deg": 225.0, "speed_ms": 50.0})
    assert abs(out["lat_deg"] + 33.85) < 1e-5 and abs(out["lon_deg"] + 151.2) < 1e-5 and abs(out["heading_deg"] - 225.0) < 0.5


def test_optional_items_may_be_missing_and_a_bad_track_is_refused():
    minimal = {"lat_deg": 54.0, "lon_deg": 25.0, "tod_s": 10.0, "track_num": 5}
    assert roundtrip(minimal, sac=1, sic=2)["track_num"] == 5
    for bad in ({**minimal, "track_num": 65536}, {**minimal, "track_num": None}, {**minimal, "lat_deg": 91}, {**minimal, "lon_deg": float("nan")},
                {"track_num": 1}, {**minimal, "sac": 300}):
        assert encode_cat062_record(bad) is None


def test_data_block_header_and_length():
    block = encode_cat062([TRACK, {"track_num": 9}, {**TRACK, "track_num": 2}])      # the second has no position: left out
    assert block[0] == 62 and int.from_bytes(block[1:3], "big") == len(block)
    assert encode_cat062([{"track_num": 9}]) == b""
    pos, seen = 3, []
    while pos < len(block):
        out, pos = _cat62_decode_cat62_record(block, pos)
        seen.append(out["track_num"])
    assert seen == [1234, 2]
