"""Service / status message categories: what the table-driven encoder writes, each category's own decoder reads back."""

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/protocols"):
    sys.path.insert(0, os.fspath(ROOT / sub))

from protocols.vendors.asterix import cat  # noqa: E402

DECODERS = {4: cat._cat4_decode_cat004, 32: cat._cat32_decode_cat032, 150: cat._cat150_decode_cat150, 8: cat._cat8_decode_cat008, 9: cat._cat9_decode_cat009, 16: cat._cat16_decode_cat016, 25: cat._cat25_decode_cat025, 240: cat._cat240_decode_cat240,
            2: cat._cat2_decode_cat002, 19: cat._cat19_decode_cat019, 23: cat._cat23_decode_cat023, 63: cat._cat63_decode_cat063,
            65: cat._cat65_decode_cat065, 247: cat._cat247_decode_cat247}


def back(category, msg):
    record = cat.encode_message_record(category, msg, sac=7, sic=9)
    assert record is not None
    return DECODERS[category](record)


def test_cat002_sector_and_rotation():
    out = back(2, {"msg_type": "sector_crossing", "tod_s": 100.5, "sector_deg": 90.0, "antenna_rotation_s": 4.0, "range_error_nm": 0.5, "azimuth_error_deg": 1.0})
    assert (out["sac"], out["sic"], out["msg_type"]) == (7, 9, "sector_crossing") and abs(out["tod_s"] - 100.5) < 1 / 128
    assert abs(out["sector_deg"] - 90.0) < 1.5 and abs(out["antenna_rotation_s"] - 4.0) < 0.01 and abs(out["range_error_nm"] - 0.5) < 0.01


def test_cat019_status_without_the_site_position():
    out = back(19, {"msg_type": "start_of_update_cycle", "tod_s": 5.0, "nogo": "operational", "overload": True, "time_source_invalid": True, "site_lat": 54.0, "site_lon": 25.0})
    assert out["msg_type"] == "start_of_update_cycle" and out["nogo"] == "operational" and out["overload"] is True and out["time_source_invalid"] is True and out["test_target_failure"] is False
    assert "site_lat" not in out and "site_lon" not in out                                    # a site position is never written


def test_cat023_service_status():
    out = back(23, {"report_type": "ground_station_status", "service_id": 3, "service_type": "adsb_ext_squitter", "tod_s": 9.0, "operational_range_nm": 120, "service_status": "normal"})
    assert out["report_type"] == "ground_station_status" and out["service_id"] == 3 and out["service_type"] == "adsb_ext_squitter" and out["service_status"] == "normal" and out["operational_range_nm"] == 120 and abs(out["tod_s"] - 9.0) < 1 / 128


def test_cat063_sensor_biases_and_partial_multifield_items_are_refused():
    out = back(63, {"service_id": 2, "tod_s": 1.0, "sensor_sac": 4, "sensor_sic": 5, "time_stamping_bias_ms": -12, "ssr_range_gain": 0.0001, "ssr_range_bias_nm": 0.25})
    assert (out["sensor_sac"], out["sensor_sic"], out["time_stamping_bias_ms"]) == (4, 5, -12) and abs(out["ssr_range_bias_nm"] - 0.25) < 0.01
    assert cat.encode_message_record(63, {"sensor_sac": 4}, 1, 2) is None                   # half of a two-field item


def test_cat065_sdps_status_and_cat247_versions_header():
    out = back(65, {"msg_type": "sdps_status", "service_id": 1, "tod_s": 3.0, "batch_number": 4, "overload": True, "service_status_report": "degradation"})
    assert out["msg_type"] == "sdps_status" and out["service_status_report"] == "degradation" and out["service_id"] == 1 and out["batch_number"] == 4 and out["overload"] is True
    out = back(247, {"service_id": 6, "tod_s": 7.25})
    assert out["service_id"] == 6 and abs(out["tod_s"] - 7.25) < 1 / 128


def test_unknown_category_and_bad_sac_and_block_header():
    assert cat.encode_message_record(999, {}) is None and cat.encode_message_record(2, {"sac": 999}) is None
    assert cat.encode_message_record(9, {"msg_type": "no_such_type"}, 1, 2) is None        # an unknown name is refused, never dropped
    block = cat.encode_message(2, [{"msg_type": "north_marker", "tod_s": 1.0}, {"sac": 999}])
    assert block[0] == 2 and int.from_bytes(block[1:3], "big") == len(block)


def test_cat016_and_cat025_without_the_reference_point_position():
    out = back(16, {"service_id": 2, "msg_type": "system_configuration", "tod_s": 4.0, "reporting_period_s": 30, "lat_deg": 54.0, "lon_deg": 25.0, "height_m": 100.0})
    assert out["msg_type"] == "system_configuration" and out["service_id"] == 2 and out["reporting_period_s"] == 30 and "lat_deg" not in out and "height_m" not in out
    out = back(25, {"report_type_raw": 5, "event_driven": True, "message_id": 123456, "service_id": 7, "tod_s": 2.5, "lat_deg": 54.0})
    assert out["report_type_raw"] == 5 and out["event_driven"] is True and out["message_id"] == 123456 and "lat_deg" not in out


def test_weather_and_video_categories():
    out = back(8, {"msg_type": "polar_vector", "tod_s": 6.0, "total_items": 321})
    assert out["total_items"] == 321 and out["msg_type"] == "polar_vector" and abs(out["tod_s"] - 6.0) < 1 / 128
    out = back(9, {"msg_type": "cartesian_vector", "tod_s": 6.0, "vector_count": 88})
    assert out["vector_count"] == 88 and out["msg_type"] == "cartesian_vector"
    video = {"msg_type": "video_message", "sequence_number": 4000000, "start_azimuth_deg": 10.0, "end_azimuth_deg": 11.0, "start_range_cells": 5, "cell_duration_ns": 100,
             "valid_octets": 8, "valid_cells": 16, "video_block_hex": "00112233" * 2, "video_block_cells": 2, "tod_s": 1.0}
    out = back(240, video)
    assert out["msg_type"] == "video_message" and out["sequence_number"] == 4000000 and out["start_range_cells"] == 5 and out["video_block_hex"] == "00112233" * 2 and out["video_block_cells"] == 2
    assert cat.encode_message_record(240, {**video, "video_block_cells": 3}, 1, 2) is not None     # the block is left out when the counts disagree, the rest is written


def test_cat032_flight_plan_message_and_cat150_plan_text():
    out = back(32, {"server_sac": 1, "server_sic": 2, "user_number": 300, "sac": 7, "sic": 9, "tod_s": 11.0, "track_num": 5000, "squawk": "2000", "callsign": "LY-ABC",
                    "plan_number": 77, "departure_airport": "EYVI", "destination_airport": "EYKA", "cleared_flight_level": 350.0, "control_centre": 4, "control_position": 12,
                    "aircraft_type": "A320", "wake_turbulence_cat": "medium"})
    assert (out["server_sac"], out["server_sic"], out["user_number"], out["sac"], out["sic"]) == (1, 2, 300, 7, 9)
    assert (out["track_num"], out["squawk"], out["callsign"], out["plan_number"]) == (5000, "2000", "LY-ABC", 77)
    assert (out["departure_airport"], out["destination_airport"], out["aircraft_type"], out["cleared_flight_level"]) == ("EYVI", "EYKA", "A320", 350.0)
    assert (out["control_centre"], out["control_position"]) == (4, 12)
    out = back(150, {"dest_centre": 1, "dest_workstation": 2, "source_centre": 3, "source_workstation": 4, "msg_type": "flight_plan_creation", "plan_ref_number": 900,
                     "callsign": "LY-ABC", "present_squawk": "2000", "departure_airport": "EYVI", "destination_airport": "EYKA", "general_air_traffic": True,
                     "complete_flight_plan": True, "in_hold": True, "cleared_flight_level": "350", "controller_id": "AB", "correlated_track_num": 12})
    assert (out["dest_centre"], out["source_workstation"], out["plan_ref_number"], out["callsign"], out["present_squawk"]) == (1, 4, 900, "LY-ABC", "2000")
    assert out["general_air_traffic"] and out["complete_flight_plan"] and out["in_hold"] and out["cleared_flight_level"] == "350" and out["controller_id"] == "AB"
    assert cat.encode_message_record(150, {"callsign": "TOO-LONG-CALLSIGN"}) is None and cat.encode_message_record(150, {"callsign": "ÄÖ"}) is None


def test_cat004_safety_net_alert():
    out = back(4, {"msg_type": "alive_message", "tod_s": 3.0, "alert_id": 12, "area_status_populated": True, "track_num_1": 77, "vertical_deviation_ft": 500.0,
                   "longitudinal_deviation_m": 320.0})
    assert out["alert_id"] == 12 and out["track_num_1"] == 77 and out["area_status_populated"] is True and out["vertical_deviation_ft"] == 500.0
    assert out["longitudinal_deviation_m"] == 320.0
