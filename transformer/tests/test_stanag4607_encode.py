"""STANAG 4607 (GMTI) encoder: what we encode, the existing decoder reads back."""

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/protocols"):
    sys.path.insert(0, os.fspath(ROOT / sub))

from protocols.vendors.stanag import stanag  # noqa: E402

HEADER = {"nationality": "LT", "security_classification": 1, "security_system": "XX", "platform_id": "UGS-1", "mission_id": 7, "job_id": 42}
DWELL = {"revisit_index": 3, "dwell_index": 9, "last_dwell_of_revisit": True, "dwell_time_s": 123.456, "sensor_lat_deg": 54.6, "sensor_lon_deg": 25.2,
         "sensor_alt_m": 150.5, "dwell_area_center_lat_deg": 54.7, "dwell_area_center_lon_deg": 25.3, "dwell_area_range_half_extent_km": 10.0,
         "dwell_area_angle_half_extent_deg": 22.5}
TARGETS = [{"target_report_index": 1, "lat_deg": 54.71, "lon_deg": 25.31, "height_m": 100, "radial_velocity_ms": -3.5, "snr_db": 20, "target_classification_code": 2,
            "target_class_probability_pct": 80, "radar_cross_section_dbsm": 5},
           {"target_report_index": 2, "lat_deg": -33.5, "lon_deg": -70.25, "height_m": -20, "radial_velocity_ms": 12.0, "snr_db": -5, "target_classification_code": 9,
            "target_class_probability_pct": 55, "radar_cross_section_dbsm": -3}]


def test_roundtrip_of_header_dwell_and_targets():
    packet = stanag._4607_encode_packet(HEADER, DWELL, TARGETS)
    header, tracks = stanag._4607_decode_packet(packet)
    assert (header["nationality"], header["platform_id"], header["mission_id"], header["job_id"], header["packet_size"]) == ("LT", "UGS-1", 7, 42, len(packet))
    assert len(tracks) == 2
    first, second = tracks
    assert first["dwell_index"] == 9 and abs(first["dwell_time_s"] - 123.456) < 0.001 and abs(first["sensor_lat_deg"] - 54.6) < 1e-6 and abs(first["sensor_alt_m"] - 150.5) < 0.01
    assert abs(first["lat_deg"] - 54.71) < 1e-6 and abs(first["lon_deg"] - 25.31) < 1e-6 and first["height_m"] == 100 and abs(first["radial_velocity_ms"] + 3.5) < 0.01
    assert first["snr_db"] == 20 and first["target_classification_code"] == 2 and first["target_class_probability_pct"] == 80 and first["radar_cross_section_dbsm"] == 5
    assert abs(second["lat_deg"] + 33.5) < 1e-6 and abs(second["lon_deg"] + 70.25) < 1e-6 and second["snr_db"] == -5 and second["target_report_index"] == 2


def test_a_field_only_some_targets_have_is_left_out_and_bad_values_are_refused():
    mixed = [TARGETS[0], {k: v for k, v in TARGETS[1].items() if k != "snr_db"}]
    _, tracks = stanag._4607_decode_packet(stanag._4607_encode_packet(HEADER, DWELL, mixed))
    assert "snr_db" not in tracks[0] and tracks[0]["height_m"] == 100
    assert stanag._4607_encode_packet({**HEADER, "platform_id": "WAY-TOO-LONG-ID"}, DWELL, TARGETS) is None
    assert stanag._4607_encode_packet(HEADER, {k: v for k, v in DWELL.items() if k != "dwell_index"}, TARGETS) is None
    assert stanag._4607_encode_packet(HEADER, DWELL, [{**TARGETS[0], "height_m": 70000}]) is None
