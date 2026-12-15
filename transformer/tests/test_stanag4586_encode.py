"""STANAG 4586 vehicle-state encoder: what we encode, the existing decoder reads back."""

import os
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/protocols"):
    sys.path.insert(0, os.fspath(ROOT / sub))

from protocols.vendors.stanag import stanag  # noqa: E402


def decode(message):
    msg_type, total, instance = struct.unpack("<HHH", message[:6])
    assert msg_type == stanag._4586_MSG_VEHICLE_STATE and total == len(message)
    return stanag._4586_decode_vehicle_state(message[6:], instance)


def test_roundtrip():
    out = decode(stanag._4586_encode_vehicle_state({"lat_deg": 54.687157, "lon_deg": 25.279652, "alt_m": 312.5, "alt_agl_m": 120.0, "heading_deg": 271.5,
                                                    "speed_ms": 23.4, "vertical_rate_ms": -1.5, "fuel_pct": 62.5, "vsm_instance": 4}))
    assert out["vsm_instance"] == 4 and abs(out["lat_deg"] - 54.687157) < 1e-6 and abs(out["lon_deg"] - 25.279652) < 1e-6 and out["alt_m"] == 312.5
    assert out["alt_agl_m"] == 120.0 and out["heading_deg"] == 271.5 and out["speed_ms"] == 23.4 and out["vertical_rate_ms"] == -1.5 and out["fuel_pct"] == 62.5


def test_without_fuel_and_refusals():
    out = decode(stanag._4586_encode_vehicle_state({"lat_deg": -33.0, "lon_deg": -70.5, "alt_m": 10.0}, instance=2))
    assert out["vsm_instance"] == 2 and "fuel_pct" not in out
    for bad in ({}, {"lat_deg": 95.0, "lon_deg": 0.0, "alt_m": 1.0}, {"lat_deg": 1.0, "lon_deg": 1.0}):
        assert stanag._4586_encode_vehicle_state(bad) is None
    assert stanag._4586_encode_vehicle_state({"lat_deg": 1.0, "lon_deg": 1.0, "alt_m": 1.0}, instance=70000) is None
