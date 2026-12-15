"""STANAG 4609 / MISB ST 0601 encoder: what we encode, the existing parser and decoder read back."""

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/protocols"):
    sys.path.insert(0, os.fspath(ROOT / sub))

from protocols.vendors.stanag import stanag  # noqa: E402

FIELDS = {"timestamp_us": 1_793_717_599_000_000, "platform_heading_deg": 271.5, "sensor_lat_deg": 54.687157, "sensor_lon_deg": 25.279652, "sensor_alt_m": 1234.5,
          "sensor_relative_azimuth_deg": 12.25, "sensor_relative_elevation_deg": -35.5, "frame_center_lat_deg": 54.7, "frame_center_lon_deg": 25.3, "frame_center_alt_m": 150.0}


def back(packet):
    key, value = stanag._4609_split_klv_packet(packet)
    assert key == stanag._4609_ST0601_LOCAL_SET_KEY
    return stanag._4609_decode_st0601(stanag._4609_parse_local_set(value))


def test_roundtrip_of_the_known_items():
    out = back(stanag._4609_encode_st0601(FIELDS))
    assert out["timestamp_us"] == FIELDS["timestamp_us"] and abs(out["platform_heading_deg"] - 271.5) < 0.01
    assert abs(out["sensor_lat_deg"] - 54.687157) < 1e-6 and abs(out["sensor_lon_deg"] - 25.279652) < 1e-6 and abs(out["sensor_alt_m"] - 1234.5) < 0.5
    assert abs(out["sensor_relative_azimuth_deg"] - 12.25) < 1e-3 and abs(out["sensor_relative_elevation_deg"] + 35.5) < 1e-3
    assert abs(out["frame_center_lat_deg"] - 54.7) < 1e-6 and abs(out["frame_center_lon_deg"] - 25.3) < 1e-6 and abs(out["frame_center_alt_m"] - 150.0) < 0.5


def test_the_checksum_is_the_st0601_one_and_unknown_tags_survive():
    packet = stanag._4609_encode_st0601({**FIELDS, "raw_tags_hex": {"3": "4d495353", "65": "01"}})
    assert int.from_bytes(packet[-2:], "big") == stanag._4609_st0601_checksum(packet[:-2])
    out = back(packet)
    assert out["raw_tags_hex"]["3"] == "4d495353" and out["raw_tags_hex"]["65"] == "01"


def test_values_outside_the_misb_range_are_refused():
    assert stanag._4609_encode_st0601({"sensor_lat_deg": 91.0}) is None and stanag._4609_encode_st0601({"platform_heading_deg": 400.0}) is None
    assert stanag._4609_encode_st0601({}) is None and stanag._4609_encode_st0601({"raw_tags_hex": {"3": "zz"}}) is None
