"""CAT-238 Service Prediction Reports, edition 1.1. The bytes are written by hand from the item descriptions and the UAP (table 3), not by an
encoder of ours. Blocking is not allowed, so each block holds one record."""

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("control", ""):
    sys.path.insert(0, str(ROOT / sub))

from protocols.vendors.asterix.cat238 import decode_record, hints  # noqa: E402

NOON = (43200 * 128).to_bytes(3, "big").hex()
PLACE = (1 << 21).to_bytes(3, "big").hex() + (-(1 << 22)).to_bytes(3, "big", signed=True).hex()     # 180/2^23 degrees: 45 N, 90 W
REPORT = ("f1f0" "0709" + NOON + "02" "00002b" "05" "65000000" "65000258" "18" "0a" "0003"
          "0002" "004a3e0002" "ffff070003"                                  # 095: tiles 74..80 out; all unknown
          "0001" "000bc6050afe7f"                                           # 096: tiles 11..34 out, -2000 to 127000 ft
          "04abcdef")                                                       # SP


def decode(record):
    data = bytes.fromhex(record)
    track, pos = decode_record(data, 0)
    assert pos == len(data)
    return track


def test_a_service_volume_definition():
    record = "fe" "0709" + NOON + "01" "00002a" "03" "0500020064" "02" "0001" + PLACE + "fffe" + PLACE
    track = decode(record)
    assert track == {"sac": 7, "sic": 9, "tod_s": 43200.0, "record_type": "service_volume_definition", "message_id": 42, "service_id": 3,
                     "iodsvd": 5, "total_tiles": 2, "tile_size_m": 1000,
                     "tiles": [{"tile_id": 1, "lat_deg": 45.0, "lon_deg": -90.0}, {"tile_id": 65534, "lat_deg": 45.0, "lon_deg": -90.0}]}
    assert hints(track) == {"event": "sensor"}


def test_a_service_prediction_report():
    track = decode(REPORT)
    assert track == {"sac": 7, "sic": 9, "tod_s": 43200.0, "record_type": "service_prediction_report", "message_id": 43, "iodsvd": 5,
                     "report_generated_unix_s": 0x65000000, "start_unix_s": 0x65000258, "time_intervals": 24, "interval_length_s": 300,
                     "total_predictions": 3, "special_purpose_hex": "abcdef", "predictions": [
                         {"tile_id": 74, "tile_count": 7, "status": "unserviceable", "offset_intervals": 0, "duration_intervals": 2},
                         {"all_tiles": True, "status": "unknown", "offset_intervals": 0, "duration_intervals": 3},
                         {"tile_id": 11, "tile_count": 24, "status": "unserviceable", "offset_intervals": 5, "duration_intervals": 10,
                          "min_alt_ft": -2000, "max_alt_ft": 127000}]}


def test_the_shortest_record():
    assert decode("80" "0709") == {"sac": 7, "sic": 9}


def test_degree_tiles_and_nothing_to_predict():
    track = decode("84" "0709" "0500028001")
    assert track["tile_size_deg"] == pytest.approx(1 / 8192, abs=1e-7)
    assert decode("8180" "0709" "05" "65000000" "65000000" "01" "01" "0000")["total_predictions"] == 0


def test_invalid_codes_are_left_out():
    assert decode("a4" "0709" "03" "0000000000") == {"sac": 7, "sic": 9}             # record type 3; 080 all zero
    assert decode("8180" "0709" "00" "00000000" "00000000" "00" "00" "0000") == {
        "sac": 7, "sic": 9, "report_generated_unix_s": 0, "start_unix_s": 0, "total_predictions": 0}
    assert decode("82" "0709" "01" "0000" + PLACE)["tiles"] == []                     # tile 0
    # status 5 is reserved, duration 0 invalid, altitudes below -2000 ft invalid
    assert decode("8120" "0709" "0001" "0000050100fd80")["predictions"] == [{"offset_intervals": 1}]


def test_a_long_list():
    assert len(decode("8140" "0709" "ea60" + "004a3e0002" * 60000)["predictions"]) == 60000


@pytest.mark.parametrize("cut", range(len(bytes.fromhex(REPORT))))
def test_a_cut_record_is_refused(cut):
    with pytest.raises(ValueError):
        decode_record(bytes.fromhex(REPORT)[:cut], 0)


def test_a_spare_item_is_refused():
    with pytest.raises(ValueError):
        decode_record(bytes.fromhex("8108" "0709" "00"), 0)
