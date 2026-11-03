"""CAT-018 encoder: what we encode, our own decoder reads back."""

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/protocols"):
    sys.path.insert(0, os.fspath(ROOT / sub))

from protocols.vendors.asterix.cat import _cat18_decode_cat018_record, encode_cat018, encode_cat018_record  # noqa: E402

TRACK = {"tod_s": 50000.25, "icao24": "4ca7b1", "callsign": "RYR123", "squawk": "2000", "alt_baro_ft": 36000.0, "speed_ms": 230.0, "heading_deg": 271.5, "sac": 7, "sic": 9}


def roundtrip(track, **kw):
    record = encode_cat018_record(track, **kw)
    out, pos = _cat18_decode_cat018_record(record, 0)
    assert pos == len(record), "the decoder must consume the whole record"
    return out


def test_roundtrip():
    out = roundtrip(TRACK)
    assert (out["sac"], out["sic"], out["icao24"], out["callsign"], out["squawk"], out["msg_type"]) == (7, 9, "4ca7b1", "RYR123", "2000", "aircraft_report")
    assert abs(out["tod_s"] - 50000.25) < 1 / 128 and abs(out["flight_level"] - 360.0) < 0.01
    assert abs(out["ground_speed_kt"] - 230.0 / 0.514444) < 0.5 and abs(out["heading_deg"] - 271.5) < 0.01


def test_refused_without_an_address():
    assert encode_cat018_record({k: v for k, v in TRACK.items() if k != "icao24"}) is None
    assert encode_cat018_record({**TRACK, "sac": 999}) is None
    block = encode_cat018([TRACK, {}])
    assert block[0] == 18 and int.from_bytes(block[1:3], "big") == len(block)
