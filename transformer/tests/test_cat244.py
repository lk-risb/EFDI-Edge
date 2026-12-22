"""CAT-244 Reference Trajectory State Vectors, edition 0.5 (working draft). The bytes are written by hand from the item layouts and the UAP
(table 2) of the EUROCONTROL SASS-C document, not by an encoder of ours."""

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("control", ""):
    sys.path.insert(0, str(ROOT / sub))

from protocols.vendors.asterix import cat244  # noqa: E402


def num(value, size):
    return value.to_bytes(size, "big", signed=value < 0).hex()


TRAJECTORY = "1234"                                                           # 010
NOON = num(43200 * 128, 3)                                                    # 020
PLACE = num(1 << 30, 4) + num(-(1 << 30), 4)                                  # 030: LSB 90/2^31 and 180/2^31: 45 N, 90 W
HEIGHT = num(1600, 2)                                                         # 040: 10000 ft
LEVEL = num(1400, 2)                                                          # 045: FL 350
GROUND = num(2048, 2)                                                         # 050: 2^-14 NM/s: 0.125 NM/s
IAS = num(1024, 2)                                                            # 055: 225 kt
MACH = num(0x8000 | 820, 2)
COURSE, MAGNETIC = num(0x4000, 2), num(0x8000, 2)                             # 060, 065: 90, 180
CLIMB, BARO_CLIMB = num(-160, 2), num(160, 2)                                 # 070, 075: -1000, 1000 ft/min
ACCEL = num(8192, 2) + num(-4096, 2) + num(2048, 2)                           # 080: 50, -25, 12.5 m/s2
TURN = num(-24, 1)                                                            # 095: -3 deg/s
POINT = num(1000, 2) + num(1 << 21, 3) + num(-(1 << 22), 3) + num(80, 2) + num(5, 1)        # 10000 ft, 45 N, 90 W, 10 min, TCP 5
LAST = num(-100, 2) + num(0, 3) + num(0, 3) + num(0x8000, 2) + num(0x80 | 0x40, 1)          # no time to go, no number, not compliant
PROFILE = "02" + POINT + LAST                                                 # 100
SELECTED = num(1200, 2)                                                       # 115: FL 300
ADDRESS = "abcdef"                                                            # 120
MODE3A = num(0o1234, 2)                                                       # 130
IDENT = num(sum(code << (42 - 6 * i) for i, code in enumerate((1, 2, 3, 49, 50, 51, 32, 32))), 6)     # 140: "ABC123  "
TYPE = b"A320".hex()                                                          # 150
EMITTER = "0a"                                                                # 160: rotorcraft
STATUS = "03"                                                                 # 170: lifeguard / medical
QUALITY = num(9 << 12 | 8 << 5 | 1 << 4 | 3 << 2, 2)                          # 180
LINK = "a0"                                                                   # 190: 1090 ES and UAT
RESERVED, SPECIAL = "03beef", "02aa"

FIRST = TRAJECTORY + NOON + PLACE + HEIGHT + LEVEL + GROUND + IAS
SECOND = COURSE + MAGNETIC + CLIMB + BARO_CLIMB + ACCEL + TURN + PROFILE
THIRD = SELECTED + ADDRESS + MODE3A + IDENT + TYPE + EMITTER + STATUS
FULL = "ffffff" + "c6" + FIRST + SECOND + THIRD + QUALITY + LINK + RESERVED + SPECIAL      # FRN 22, 23, 27, 28
SHORT = "e0" + TRAJECTORY + NOON + PLACE


def decode(record):
    data = bytes.fromhex(record)
    track, end = cat244.decode_record(data, 0)
    assert end == len(data)
    return track


def test_a_full_record():
    t = decode(FULL)
    assert t["simulated"] is True and t["track_num"] == 0x1234 and t["uid"] == "REFTRAJ-4660" and t["tod_s"] == 43200.0
    assert t["lat_deg"] == 45.0 and t["lon_deg"] == -90.0
    assert t["geo_alt_m"] == 3048.0 and t["alt_baro_ft"] == 35000
    assert t["speed_ms"] == 231.5 and t["ias_kt"] == 225.0 and "mach" not in t
    assert t["heading_deg"] == 90.0 and t["mag_hdg_deg"] == 180.0
    assert t["geo_vr_fpm"] == -1000 and t["baro_vr_fpm"] == 1000 and t["vertical_rate_ms"] == -5.08
    assert (t["along_accel_ms2"], t["across_accel_ms2"], t["vaccel_ms2"], t["track_angle_rate_degs"]) == (50.0, -25.0, 12.5, -3.0)
    assert t["trajectory_points"] == [
        {"alt_m": 3048.0, "lat_deg": 45.0, "lon_deg": -90.0, "time_to_go_min": 10.0, "tcp_number": 5, "tcp_compliant": True},
        {"alt_m": -304.8, "lat_deg": 0.0, "lon_deg": 0.0, "tcp_compliant": False}]
    assert t["selected_alt_ft"] == 30000
    assert t["icao24_raw"] == "abcdef" and "icao24" not in t       # made up: it must not take over the marker of the real aircraft
    assert t["squawk"] == "1234" and t["callsign"] == "ABC123" and t["aircraft_type"] == "A320"
    assert (t["emitter_category"], t["emitter_category_str"]) == (10, "rotorcraft")
    assert (t["priority_status"], t["emergency_code"], t["emergency_str"]) == (2, 2, "LIFEGUARD/MEDICAL")
    assert (t["nac_p"], t["nic"], t["nic_baro"], t["sil"], t["position_accuracy_m"]) == (9, 8, True, 3, 30)
    assert (t["es1090_operational"], t["vdl4_operational"], t["uat_operational"]) == (True, False, True)
    assert t["re_hex"] == "beef" and t["sp_hex"] == "aa"
    assert cat244.hints(t) == {"event": "track"}


def test_the_shortest_record_and_two_in_one_block():
    data = bytes.fromhex(SHORT + SHORT.replace(TRAJECTORY, "0001", 1))
    first, pos = cat244.decode_record(data, 0)
    second, end = cat244.decode_record(data, pos)
    assert end == len(data) and (first["uid"], second["uid"]) == ("REFTRAJ-4660", "REFTRAJ-1") and second["simulated"] is True
    assert decode("80" + TRAJECTORY)["simulated"] is True and cat244.hints(decode("80" + TRAJECTORY)) is None


def test_air_speed_as_mach():
    t = decode(FULL.replace(FIRST, FIRST[:-4] + MACH))
    assert t["mach"] == 0.82 and "ias_kt" not in t


@pytest.mark.parametrize("item, code, names", [
    (MODE3A, num(0x8000 | 0o1234, 2), ("squawk",)),                 # V = 1: not validated
    (SELECTED, num(0x8000 | 1200, 2), ("selected_alt_ft",)),        # V = 1: invalid
    (PROFILE, "00", ("trajectory_points",)),
    (EMITTER + STATUS, "02" + STATUS, ("emitter_category", "emitter_category_str")),  # reserved
    (EMITTER + STATUS, EMITTER + "00", ("priority_status", "emergency_code")),
    (EMITTER + STATUS, EMITTER + "07", ("priority_status", "emergency_code")),
    (IDENT, "0" * 12, ("callsign",)),
    (TYPE, "00000000", ("aircraft_type",)),
    (QUALITY, num(12 << 12 | 12 << 5, 2), ("nac_p", "nic", "position_accuracy_m")),
])
def test_invalid_codes_leave_fields_out(item, code, names):
    assert FULL.count(item) == 1
    assert not set(names) & set(decode(FULL.replace(item, code)))


def test_no_emergency_is_not_an_emergency():
    t = decode(FULL.replace(EMITTER + STATUS, EMITTER + "01"))
    assert t["priority_status"] == 0 and "emergency_code" not in t


def test_a_cut_record_is_refused():
    data = bytes.fromhex(FULL)
    for cut in range(len(data)):
        with pytest.raises(ValueError):
            cat244.decode_record(data[:cut], 0)


def test_a_spare_item_is_refused():
    with pytest.raises(ValueError):
        cat244.decode_record(bytes.fromhex("01010120"), 0)      # fourth FSPEC octet, FRN 24
