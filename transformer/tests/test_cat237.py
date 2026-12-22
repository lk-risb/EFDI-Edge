"""CAT-237 Aeronautical Data Messages, edition 1.2: NOTAM, SNOWTAM, ASHTAM, BIRDTAM, METAR, minimum QNH. The bytes are written by hand from the
item descriptions and the UAP (table 3) of EUROCONTROL-SPEC-0149-32, not by an encoder of ours.
Shifts below are the document's bit number less one."""

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("control", ""):
    sys.path.insert(0, str(ROOT / sub))

from protocols.vendors.asterix.cat237 import decode_record, hints  # noqa: E402


def word(value, octets):
    return value.to_bytes(octets, "big").hex()


def text(value, head=1):
    return word(len(value), head) + value.encode().hex()


def chars(value, octets=None):
    return value.encode().ljust(octets or len(value), b"\0").hex()


def decode(record):
    data = bytes.fromhex(record)
    track, pos = decode_record(data, 0)
    assert pos == len(data)
    return track


RUNWAY = (27 << 106 | 1 << 104 | (8 | 5) << 100 | (8 | 3) << 96 | 6 << 88 | 10 << 84 | 15 << 80 | (8 | 1) << 76 | (8 | 3) << 72
          | (0x80 | 12) << 60 | 0x80 << 52 | (0x80 | 45) << 36 | (0x8000 | 2800) << 20 | 1 << 19 | 1 << 17 | 1 << 15 | (0x80 | 35) << 7)

ASHTAM = ("fff8" + text("ABC") + text("VOLC") + text("1234-56") + "d6ffb8" + text("NAV") + "0019010e" + "03" + "02d6ffb8d7ffb9"
          + "c014" + text("W44") + text("L775") + text("VAAC"))

PREVISION = (1 << 117 | (0x800 | 600) << 105 | (0x800 | 720) << 93 | (0x100 | 160) << 80 | (0x80 | 9) << 72 | (0x80 | 15) << 64
             | (0x10 | 7) << 59 | (0x100 | 30) << 50 | 1 << 48 | int.from_bytes(b"RA", "big") << 32)

METAR = ("ffffc0"
         "40"                                                               # 1 automated, METAR present
         "9b0c"                                                             # 2 270 degrees, 12 kt
         "181e"                                                             # 3 240 to 300 degrees
         "19"                                                               # 4 25 kt
         "6420" "1e50"                                                      # 5, 6 visibility 5000 m north-east, 1500 m south
         "01251880"                                                         # 7 runway 09 left, 600 m, downward
         + "02" + chars("LIRA")                                             # 8
         + "02" "8414" "4000"                                               # 9 BKN CB 2000 ft, NSC
         + "1ff9"                                                           # 10 15.5 and -3.5 degrees C
         + "03f5"                                                           # 11
         + "01" + chars("SH")                                               # 12
         + "01" "6e20"                                                      # 13 runway 27 right, landing
         + "2794"                                                           # 14
         + "01" + word(27 << 26 | 2 << 20 | 5 << 16 | 12 << 8 | 95, 4)      # 15
         + "01" + word(PREVISION, 15))                                      # 16

FULL = ("fffffffff0"
        "0709" "01" "05" "02" "02"                                          # 010 000 011 015 020
        "0304"                                                              # 030 codes 1 and 2
        + word(100, 4)                                                      # 040
        + chars("XXAAZQZX") + chars("XXBB", 8)                              # 050 060
        + "007b98c1" "007a98c1"                                             # 070 080
        + chars("XXXX") + chars("MRLC") + "1940"                            # 090 100 110
        + "802880c80037fffd0064"                                            # 120
        + "02" + chars("XXAAXXBB")                                          # 130
        + word(86400, 4) + "80" + word(172800, 4)                           # 140 150
        + text("0600 1800") + text("HELLO ")                                # 160 170
        + "40fffc8064"                                                      # 180
        + "01" + word(RUNWAY, 14)                                           # 190
        + text("SFT")                                                       # 195
        + "01010280"                                                        # 200
        + "0180c1b20000"                                                    # 210
        + ASHTAM                                                            # 220
        + "02" + chars("NKKF") + "ffff04" + chars("AABBCC") + "09"          # 230
        + METAR                                                             # 240
        + "02" + "03f503e6"                                                 # 250
        + chars("MSG00001")                                                 # 260
        + "03abcd"                                                          # SP
        + text("WORLD", 2))                                                 # 171


def test_the_header_and_notam_items():
    track = decode(FULL)
    expected = {"sac": 7, "sic": 9, "message_type": "notamn", "local_id": 5, "service_id": 2, "message_category": "flight_safety",
                "error_codes": [1, 2], "filed_unix_s": 1577836900, "originator": "XXAAZQZX", "destination": "XXBB",
                "notam_number": 123, "notam_year": 24, "notam_series": "A", "replaced_number": 122, "replaced_year": 24, "replaced_series": "A",
                "fir": "XXXX", "notam_code": "QMRLC", "notam_flags": ["ifr", "vfr", "flight_operations", "aerodrome"],
                "notam_lower_ft": 1000, "notam_upper_ft": 5000, "lat_deg": 55.0, "lon_deg": -3.0, "radius_km": 18.52,
                "locations": ["XXAA", "XXBB"], "start_unix_s": 1577923200, "end_unix_s": 1578009600, "end_estimated": True,
                "schedule": "0600 1800", "text": "HELLO WORLD", "limit_reference": "msl", "lower_ft": -100, "upper_ft": 2500,
                "min_qnh_hpa": [1013, 998], "message_id": "MSG00001", "special_purpose_hex": "abcd"}
    assert {k: track.get(k) for k in expected} == expected
    assert "uid" not in track and "permanent" not in track
    assert hints(track) == {"event": "message"}


def test_the_snowtam_items():
    track = decode(FULL)
    assert track["runways"] == [{
        "runway": 27, "side": "left", "rwycc_1": 5, "rwycc_2": 3, "condition_1": "ice", "condition_2": "wet", "coverage_max_pct_1": 50,
        "coverage_max_pct_2": 100, "depth_mm_1": 12, "depth_mm_2": 0, "width_m": 45, "reduced_length_m": 2800, "drifting_snow": True,
        "loose_sand": False, "chemical_treatment": True, "snow_banks": False, "snow_banks_adjacent": True, "friction_coefficient": 0.35}]
    assert track["friction_method"] == "SFT"
    assert track["taxiways"] == [{"taxiway": [1, 2], "snow_banks": True, "poor_on_all": False}]
    assert track["aprons"] == [{"poor_on_all": False, "apron": "A2"}]


def test_the_ashtam_and_birdtam_items():
    track = decode(FULL)
    expected = {"fir_name": "ABC", "volcano_name": "VOLC", "volcano_number": "1234-56", "volcano_lat_deg": -42, "volcano_lon_deg": -72,
                "navaid": "NAV", "navaid_distance_nm": 25, "navaid_direction_deg": 270, "volcano_alert": "orange",
                "ash_polygon": [[-42, -72], [-41, -71]], "ash_movement": "NE", "ash_speed_kt": 20, "affected_airways": "W44",
                "closed_airways": "L775", "information_source": "VAAC",
                "bird_areas": [{"zones": ["NK", "KF"], "intensity": 4}, {"zones": ["AA", "BB", "CC"]}]}
    assert {k: track.get(k) for k in expected} == expected


def test_the_metar_items():
    track = decode(FULL)
    expected = {"report_source": "automatic", "wind_dir_deg": 270, "wind_speed_kt": 12, "wind_dir_from_deg": 240, "wind_dir_to_deg": 300,
                "wind_max_kt": 25, "visibility_m": 5000, "visibility_dir": "NE", "min_visibility_m": 1500, "min_visibility_dir": "S",
                "rvr": [{"runway": 9, "side": "left", "rvr_m": 600, "tendency": "down", "exceeded": False}],
                "weather": ["LI", "RA"], "clouds": [{"cover": "bkn", "type": "cb", "base_ft": 2000}, {"cover": "nsc"}],
                "temp_c": 15.5, "dew_point_c": -3.5, "qnh_hpa": 1013, "recent_weather": ["SH"],
                "wind_shear": [{"runway": 27, "side": "right", "scope": "runway", "phase": "landing"}], "sea_level_pressure_hpa": 1013.2,
                "runway_states": [{"runway": 27, "deposit_code": 2, "extent_code": 5, "depth_code": 12, "friction_code": 95}],
                "forecasts": [{"type": "becmg", "from_min": 600, "until_min": 720, "visibility_m": 8000, "wind_dir_deg": 90,
                               "wind_speed_kt": 15, "cloud_cover": "sct", "cloud_base_ft": 3000, "weather": ["RA"]}]}
    assert {k: track.get(k) for k in expected} == expected
    assert "wind_variable" not in track and "speed_ms" not in track and "heading_deg" not in track


def test_the_shortest_record():
    assert decode("c4" "0709" "00" "00") == {"sac": 7, "sic": 9, "message_type": "error", "error_codes": [0]}


def test_a_permanent_message_has_no_end():
    track = decode("c10110" "0709" "01" "4000000000")
    assert track["permanent"] is True and "end_unix_s" not in track


def test_unknown_and_unpopulated_codes_are_left_out():
    head = "c8" "0709" "c8" "09"                                           # message type 200, category 9
    assert decode(head) == {"sac": 7, "sic": 9}
    # 070 with year and series not populated, 120 with no limits and a latitude of 91 degrees, 180 with no limits
    track = decode("c12180" "0709" "01" "007b0000" "00000000005b00000000")
    assert track == {"sac": 7, "sic": 9, "message_type": "notamn", "notam_number": 123}
    track = decode("c10102" "0709" "01" "0000000000")
    assert track == {"sac": 7, "sic": 9, "message_type": "notamn", "limit_reference": "agl"}
    bad_runway = word(15 << 100 | 15 << 88 | 15 << 84 | 15 << 80 | 15 << 76, 14)     # code 7, no information, coverage 7
    [runway] = decode("c1010180" "0709" "05" "01" + bad_runway)["runways"]
    assert set(runway) == {"drifting_snow", "loose_sand", "chemical_treatment", "snow_banks", "snow_banks_adjacent"}
    over = word(15 << 100 | 15 << 88 | 15 << 84 | 15 << 80 | 15 << 76 | (0x80 | 101) << 7, 14)    # friction 1.01, the range ends at 1
    assert "friction_coefficient" not in decode("c1010180" "0709" "05" "01" + over)["runways"][0]
    # METAR: variable wind without a direction, visibility above 12.5 km, compass 9
    track = decode("c1010102" "0709" "0a" "48" "008c" "ff90")
    assert track["wind_variable"] is True and track["wind_speed_kt"] == 12 and "wind_dir_deg" not in track
    assert "visibility_m" not in track and "visibility_dir" not in track


@pytest.mark.parametrize("cut", range(len(bytes.fromhex(FULL))))
def test_a_cut_record_is_refused(cut):
    with pytest.raises(ValueError):
        decode_record(bytes.fromhex(FULL)[:cut], 0)


@pytest.mark.parametrize("record", ["c101010108" "0709" "01" "00",       # not in the UAP (FRN 33)
                                    "c1010108" "0709" "07" "0101020000"])  # ASHTAM with a second extension
def test_what_the_document_does_not_have_is_refused(record):
    with pytest.raises(ValueError):
        decode_record(bytes.fromhex(record), 0)
