"""CAT-061 SDPS session and service control, edition 1.2. The bytes are written by hand from the item descriptions and the UAP (table 3)."""

import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("control", ""):
    sys.path.insert(0, str(ROOT / sub))

from protocols.vendors.asterix.cat61 import decode_record, hints  # noqa: E402

NOON = (43200 * 128).to_bytes(3, "big").hex()                                                   # 020, 1/128 s
AREA = "03" "00800000ff000000" "0000000000000000" "ff80000001000000"                            # 060, 180/2^25 degrees
SELECTOR = ("ffc0"                                                                              # 130: all nine subfields
            "02" "0123" "ffff" "01" "abcdef" "01" "0420f1cb3820"                                # track numbers, address, "ABC123"
            "01" "9280" "01" + b"XXAA".hex() + "01" + b"XXBB".hex() + "01" + b"AB1 ".hex() +    # code family with wildcards A and D
            "01" "0709" "aad1b700")                                                             # control position, categories
CYCLE = ((1 << 38) | (10 << 32) | (5 << 28) | (100 << 16) | (3 << 8) | 64).to_bytes(5, "big").hex()     # 220
TRIGGERS = "bff8" "95" "00a0" "40" "08" "40" "0a" "08" "04" "10" "1e" "05"                              # 240
SENSOR_CRITERIA = "ffc0" "003c" "80" "0032" "0080" "0064" "4000" "0040" "00c8" "2000"                   # 380

FULL = ("ffffff86" "0709" "21" "05" "03" + NOON + "02" "04" "80" + AREA + "ffc4" "0578" "020709" + SELECTOR + "83410102" + CYCLE
        + "070981010200" + TRIGGERS + "02" "0001" "0102" "02" "0102" "0304" "8180" "000a" + SENSOR_CRITERIA + "03abcd" "02ee")
SHORT = "e8" "0709" "11" "05" + NOON                                                            # a request for connection


def decode(hex_):
    record, pos = decode_record(bytes.fromhex(hex_), 0)
    assert pos == len(hex_) // 2
    return record


def test_a_full_record():
    record = decode(FULL)
    assert json.loads(json.dumps(record)) == record
    assert (record["sac"], record["sic"], record["msg_type"], record["user_id"], record["service_id"]) == (7, 9, "service_definition_request", 5, 3)
    assert (record["tod_s"], record["batch_number"], record["application_version"], record["default_volume"]) == (43200.0, 2, 4, "sdps_coverage")
    assert record["geographical_area"] == [{"lat_deg": 45.0, "lon_deg": -90.0}, {"lat_deg": 0.0, "lon_deg": 0.0}, {"lat_deg": -45.0, "lon_deg": 90.0}]
    assert (record["lower_limit_fl"], record["upper_limit_fl"], record["connection_report_codes"]) == (-15.0, 350.0, [7, 9])
    assert record["track_selector"] == {
        "track_numbers": [291, 32767], "icao24": ["abcdef"], "callsigns": ["ABC123"], "mode3a_codes": ["x20x"],
        "departure_airports": ["XXAA"], "destination_airports": ["XXBB"], "aircraft_types": ["AB1"],
        "control_positions": [{"centre": 7, "position": 9}],
        "categories": {"reports": "live_and_simulated", "combined": True, "psr": False, "ssr": True, "mode_s": False, "ads": True,
                       "altitude": "flight_level_only", "flight_plan": "uncorrelated_only", "exclude_tentative": True, "exclude_spi": False,
                       "traffic": "gat", "ifr": True, "vfr": False, "cvfr": True, "rvsm": "exempt", "iff": "not_replying_only",
                       "exclude_military_emergency": True, "exclude_military_identification": False}}
    assert record["selected_track_items"] == [1, 7, 9, 28]
    assert record["cyclic_update"] == {"scanning": "by_column", "scanning_period_batches": 10, "batch_period_s": 0.5, "update_period_s": 10.0,
                                       "extra_delay_s": 0.3, "max_flow_kbytes_s": 64}
    assert record["radar_sync"] == {"main_radar": {"sac": 7, "sic": 9}, "update_without_plot": True, "backup_radars": [{"sac": 1, "sic": 2}]}
    assert record["trigger_criteria"] == {
        "events": ["track_life", "flight_plan", "correlation", "mode_of_flight"], "vertical_rate_fpm": 1000.0, "position_nm": 1.0,
        "turn_rate_degs": 2.0, "track_angle_deg": 45.0, "ground_speed_kt": 10, "acceleration_ms2": 0.5, "altitude_ft": 100,
        "factor_k": 2.0, "refresh_period_s": 30, "minimal_period_s": 5}
    assert record["service_report_codes"] == [1, 258] and record["selected_sensors"] == [{"sac": 1, "sic": 2}, {"sac": 3, "sic": 4}]
    assert record["selected_sensor_items"] == [1, 8] and record["sensor_update_period_s"] == 10
    assert record["sensor_criteria"] == {
        "refresh_period_s": 60, "sensor_status_change": True, "time_bias_s": 0.05, "ssr_range_bias_nm": 1.0, "ssr_range_gain": 0.0001,
        "ssr_azimuth_bias_deg": 90.0, "psr_range_bias_nm": 0.5, "psr_range_gain": 0.0002, "psr_azimuth_bias_deg": 45.0}
    assert (record["re_hex"], record["sp_hex"]) == ("abcd", "ee")
    assert not {"lat_deg", "lon_deg", "uid", "squawk", "callsign", "track_num", "icao24"} & set(record)
    assert hints(record) == {"event": "message"}


def test_the_shortest_record():
    assert decode(SHORT) == {"sac": 7, "sic": 9, "msg_type": "connection_request", "user_id": 5, "tod_s": 43200.0}


def test_unknown_codes_and_impossible_values_leave_fields_out():
    assert "msg_type" not in decode("c0" "0709" "37")
    assert decode("0180" "00") == {"default_volume": "most_recent"}
    assert decode("0140" "03" + "7fffffff00000000" * 3) == {}                                  # a vertex off the earth: no area at all
    assert decode("0120" "8000") == {}                                                          # lower limit below -15 FL
    categories = decode("0104" "0140" "c1e00000")["track_selector"]["categories"]              # SIM 11, VALT 11, FPC 11
    assert not {"reports", "altitude", "flight_plan"} & set(categories)
    assert decode("010180" "c000000000")["cyclic_update"].keys().isdisjoint({"scanning"})
    assert "max_flow_kbytes_s" not in decode("010180" "00000000ff")["cyclic_update"]


@pytest.mark.parametrize("record", ["0140" "02" + "00" * 16,      # fewer than three vertices
                                    "0104" "0120",                # 130: a spare presence bit
                                    "010120" "4000",              # 240: subfield 2 is spare
                                    "01010180" "0120",            # 380: a spare presence bit
                                    "01010140"])                  # FRN 23 to 26 are not used
def test_impossible_records_are_refused(record):
    with pytest.raises(ValueError):
        decode(record)


def test_several_records_follow_each_other():
    data, pos, records = bytes.fromhex(FULL + SHORT + FULL), 0, []
    while pos < len(data):
        record, pos = decode_record(data, pos)
        records.append(record)
    assert len(records) == 3 and records[0] == records[2] and pos == len(data)


@pytest.mark.parametrize("cut", range(1, len(bytes.fromhex(FULL))))
def test_a_cut_record_is_refused(cut):
    with pytest.raises(ValueError):
        decode_record(bytes.fromhex(FULL)[:cut], 0)


def test_the_vector_file():
    vector = json.loads((ROOT / "tests/vectors/cat61/full-report.json").read_text())
    block = bytes.fromhex(vector["input_hex"])
    assert block[0] == 61 and int.from_bytes(block[1:3], "big") == len(block)
    record, pos = decode_record(block, 3)
    assert pos == len(block) and {key: record[key] for key in vector["expect"][0]["record"]} == vector["expect"][0]["record"]
