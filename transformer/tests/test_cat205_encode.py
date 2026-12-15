"""CAT-205 encoder: what we encode, our own decoder reads back."""

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/protocols"):
    sys.path.insert(0, os.fspath(ROOT / sub))

from protocols.vendors.asterix.cat import _cat205_decode_cat205_record, encode_cat205, encode_cat205_record  # noqa: E402

TRACK = {"lat_deg": 54.687157, "lon_deg": 25.279652, "tod_s": 50000.25, "track_num": 4321, "report_number": 9, "position_uncertainty_m": 500.0, "sac": 7, "sic": 9}


def roundtrip(track, **kw):
    record = encode_cat205_record(track, **kw)
    out, pos = _cat205_decode_cat205_record(record, 0)
    assert pos == len(record), "the decoder must consume the whole record"
    return out


def test_roundtrip():
    out = roundtrip(TRACK)
    assert (out["sac"], out["sic"], out["track_num"], out["report_number"], out["msg_type"]) == (7, 9, 4321, 9, "system_position_report")
    assert abs(out["lat_deg"] - TRACK["lat_deg"]) < 1e-5 and abs(out["lon_deg"] - TRACK["lon_deg"]) < 1e-5
    assert abs(out["tod_s"] - 50000.25) < 1 / 128 and out["position_uncertainty_m"] == 500


def test_minimal_and_refused():
    assert abs(roundtrip({"lat_deg": -33.0, "lon_deg": -70.5, "tod_s": 1.0}, sac=1, sic=2)["lat_deg"] + 33.0) < 1e-5
    for bad in ({}, {"lat_deg": 95, "lon_deg": 0}, {**TRACK, "report_number": 300}, {**TRACK, "track_num": 70000}):
        assert encode_cat205_record(bad) is None
    block = encode_cat205([TRACK, {}])
    assert block[0] == 205 and int.from_bytes(block[1:3], "big") == len(block)
