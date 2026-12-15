"""CAT-017 encoder: what we encode, our own decoder reads back."""

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/protocols"):
    sys.path.insert(0, os.fspath(ROOT / sub))

from protocols.vendors.asterix.cat import _cat17_decode_cat017_record, encode_cat017, encode_cat017_record  # noqa: E402

TRACK = {"lat_deg": 54.7, "lon_deg": 25.0, "tod_s": 50000.25, "icao24": "4ca7b1", "squawk": "2000", "alt_baro_ft": 36000.0, "speed_ms": 230.0, "heading_deg": 271.5, "sac": 7, "sic": 9}


def roundtrip(track, **kw):
    record = encode_cat017_record(track, **kw)
    out, pos = _cat17_decode_cat017_record(record, 0)
    assert pos == len(record), "the decoder must consume the whole record"
    return out


def test_roundtrip():
    out = roundtrip(TRACK)
    assert (out["sac"], out["sic"], out["icao24"], out["squawk"], out["msg_type"]) == (7, 9, "4ca7b1", "2000", "track_data")
    assert abs(out["lat_deg"] - 54.7) < 1e-3 and abs(out["lon_deg"] - 25.0) < 1e-3
    assert abs(out["flight_level"] - 360.0) < 0.01 and abs(out["ground_speed_kt"] - 230.0 / 0.514444) < 0.5 and abs(out["heading_deg"] - 271.5) < 0.01


def test_a_position_the_item_cannot_hold_or_no_address_is_refused():
    assert encode_cat017_record({**TRACK, "lon_deg": 180.0}) is None          # +180 does not fit a signed 24 bit value; 54.7 degrees north now does
    assert encode_cat017_record({k: v for k, v in TRACK.items() if k != "icao24"}) is None
    assert encode_cat017([{}]) == b""
    block = encode_cat017([TRACK])
    assert block[0] == 17 and int.from_bytes(block[1:3], "big") == len(block)
