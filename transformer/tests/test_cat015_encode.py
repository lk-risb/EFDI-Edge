"""CAT-015 encoder: what we encode, our own decoder reads back."""

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/protocols"):
    sys.path.insert(0, os.fspath(ROOT / sub))

from protocols.vendors.asterix.cat import _cat15_decode_cat015_record, encode_cat015, encode_cat015_record  # noqa: E402

TRACK = {"lat_deg": 54.687157, "lon_deg": 25.279652, "tod_s": 50000.25, "track_num": 4321, "geo_alt_m": 120.5, "speed_ms": 30.0, "heading_deg": 90.0, "sac": 7, "sic": 9}


def roundtrip(track, **kw):
    record = encode_cat015_record(track, **kw)
    out, pos = _cat15_decode_cat015_record(record, 0)
    assert pos == len(record), "the decoder must consume the whole record"
    return out


def test_roundtrip():
    out = roundtrip(TRACK)
    assert (out["sac"], out["sic"], out["track_num"], out["msg_type"]) == (7, 9, 4321, "measurement_track")
    assert abs(out["lat_deg"] - TRACK["lat_deg"]) < 1e-6 and abs(out["lon_deg"] - TRACK["lon_deg"]) < 1e-6
    assert abs(out["tod_s"] - 50000.25) < 1 / 128 and abs(out["geo_height_m"] - 120.5) < 0.01
    assert abs(out["hvel_x_ms"] - 30.0) < 0.02 and abs(out["hvel_y_ms"]) < 0.02


def test_minimal_and_refused():
    out = roundtrip({"lat_deg": -33.0, "lon_deg": -70.5, "tod_s": 1.0}, sac=1, sic=2)
    assert abs(out["lat_deg"] + 33.0) < 1e-6
    for bad in ({}, {"lat_deg": 95, "lon_deg": 0}, {**TRACK, "track_num": 70000}, {**TRACK, "sac": 999}):
        assert encode_cat015_record(bad) is None
    assert encode_cat015([{}]) == b""
