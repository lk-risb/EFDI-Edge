"""CAT-033 ADS-B Reports, edition 1.1 (FAA, 6 April 2021). The bytes are written by hand from the item layouts and the UAP (table 1-1) of
SPEC-0149-12, not by an encoder of ours. `bits` takes (value, lowest bit) with the bit numbers of the document (bit 1 = last)."""

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("control", ""):
    sys.path.insert(0, str(ROOT / sub))

from protocols.vendors.asterix import cat33  # noqa: E402


def bits(size, *fields):
    word = 0
    for value, low in fields:
        word |= value << (low - 1)
    return word.to_bytes(size, "big").hex()


def signed24(value):
    return value & 0xFFFFFF


SOURCE = "0709"                                                              # 1: SAC 7, SIC 9
VERSION = bits(1, (1, 6), (3, 1))                                            # 2: experimental, version 3
LINK = bits(1, (2, 5), (1, 4))                                               # 3: link version 2, 1090 ES
TIMES = (43200 * 128).to_bytes(3, "big").hex() + "03"                        # 4: noon; velocity 0.3 s later than... (sign 0 = before)
ADDRESS = bits(4, (2, 30), (1, 29), (0xABCDEF, 1))                           # 5: terminal volume, RFI flag, ICAO address
QUALITY = bits(3, (1, 24), (8, 20), (1, 19), (3, 17), (1, 16), (9, 12), (1, 9), (1, 10), (3, 7), (1, 6), (2, 3), (1, 1))     # 6
PLACE = bits(6, (1 << 21, 25), (signed24(-(1 << 21)), 1))                    # 7: 45 N, 45 W
PRESSURE = bits(2, (2, 15), (1400, 1))                                       # 8: 25 ft source, 35000 ft
AIRBORNE = bits(5, (1, 37), (1201, 25), (0, 24), (1601, 12), (1, 11), (21, 1))  # 9: GNSS rate, 300 kt south, 400 kt east, 640 ft/min down
SURFACE = bits(4, (1, 32), (256, 20), (81, 9), (5, 5))                       # 10: valid true track 90 deg, 10 kt, size code 5
MODE3A = bits(2, (1, 13), (0o1234, 1))                                       # 11: valid
IDENT = bits(6, (1, 43), (2, 37), (3, 31), (49, 25), (50, 19), (32, 13), (32, 7), (32, 1))     # 12: "ABC12   "
EMITTER = bits(1, (7, 3))                                                    # 13: rotorcraft
STATUS = bits(1, (1, 7), (2, 5), (5, 1))                                     # 14: ident, temporary alert, unlawful interference
GEOMETRIC = bits(2, (5608, 1))                                               # 15: 35050 ft
MODES = bits(2, (2, 14), (1, 13), (1, 12), (1, 11), (1, 10), (25, 3), (1, 2), (1, 1))          # 16
# 17: ARA one direction, corrective, downward; RAC "not below"; TTI 1; threat 4CA7B1
RA = bits(6, (0b111, 46), (1, 34), (1, 27), (0x4CA7B1, 3))
TOMR = bits(4, (1, 32), (1 << 29, 1))                                        # 18: -0.5 s (LSB 2/2^31 s)
ANTENNA = bits(1, (0b101, 6), (6, 1))                                        # 19: 2 m right, 10 m aft
STATE = bits(5, (1, 40), (1001, 29), (267, 20), (1, 19), (256, 10), (1, 9), (1, 8), (0, 7), (1, 6), (0, 5), (1, 4))            # 20
DATA_QUALITY = bits(2, (3, 15), (2, 13), (1, 11), (2, 9), (5, 5), (1, 4), (6, 1))             # 21
QUALIFIER = bits(3, (7, 22), (3, 17), (1234, 5), (2, 1))                     # 22
REPORT = "0f4240"                                                            # 23: 1000000
ORIGIN = "000000"                                                            # 24: reserved

HEADER = SOURCE + VERSION + LINK + TIMES + ADDRESS + QUALITY + PLACE + PRESSURE
MIDDLE = MODE3A + IDENT + EMITTER + STATUS + GEOMETRIC + MODES + RA
TAIL = TOMR + ANTENNA + STATE + DATA_QUALITY + QUALIFIER + REPORT + ORIGIN
FLYING = "ffdfffe0" + HEADER + AIRBORNE + MIDDLE + TAIL
TAXIING = "ffbfffe0" + HEADER + SURFACE + MIDDLE + TAIL
MINIMAL = "8f80" + SOURCE + ADDRESS + QUALITY + PLACE + PRESSURE     # 1, 5, 6, 7, 8


def decode(record):
    data = bytes.fromhex(record)
    track, end = cat33.decode_record(data, 0)
    assert end == len(data)
    return track


def test_a_full_airborne_report():
    t = decode(FLYING)
    assert (t["sac"], t["sic"], t["version_number"], t["version_experimental"]) == (7, 9, 3, True)
    assert (t["link_version"], t["link_technology"]) == (2, "1090es")
    assert t["tod_s"] == 43200.0 and t["velocity_age_s"] == 0.3
    assert t["icao24"] == "abcdef" and t["addr_type"] == "icao24" and t["target_sv_type"] == "terminal" and t["rfi_area"] is True
    assert "duplicate_address" not in t
    assert (t["utc_coupled"], t["nic"], t["sil"], t["sil_per_sample"], t["nac_p"], t["nac_v"], t["nic_baro"]) == (True, 8, 3, True, 9, 2, True)
    assert t["position_accuracy_m"] == 30 and t["separation_threshold"] == "terminal" and t["test_target"] is True and t["position_validated"] is True
    assert t["lat_deg"] == 45.0 and t["lon_deg"] == -45.0
    assert t["alt_baro_ft"] == 35000 and t["alt_res"] == "25ft" and t["geo_alt_m"] == pytest.approx(35050 * .3048, abs=.05)
    assert t["speed_ms"] == pytest.approx(500 * 1852 / 3600, abs=.001) and t["heading_deg"] == pytest.approx(126.87, abs=.01)
    assert t["geo_vr_fpm"] == -640 and t["vertical_rate_ms"] == pytest.approx(-3.251, abs=.001) and "baro_vr_fpm" not in t
    assert t["squawk"] == "1234" and t["callsign"] == "ABC12"
    assert (t["emitter_category"], t["emitter_category_str"]) == (10, "rotorcraft")
    assert t["spi"] is True and t["alert"] == "temporary" and (t["emergency_code"], t["emergency_str"]) == (5, "UNLAWFUL INTERFERENCE")
    assert t["validation_type"] == "external_reference" and t["validation_distance_nm"] == 1.0 and t["ident_switch"] is True
    assert (t["single_antenna"], t["uat_in"], t["es1090_in"], t["tcas_operational"], t["acas_ra_active"]) == (True, True, True, True, True)
    assert t["acas_ra_hex"] == "30" + RA and t["acas_ra_sense"] == "DESCEND" and t["acas_rac"] == ["do_not_pass_below"]
    assert t["threat_icao24"] == "4ca7b1"
    assert t["tomr_fraction_s"] == -0.5 and t["gps_offset_lateral_m"] == 2 and t["gps_offset_longitudinal_m"] == 10
    assert t["selected_alt_ft"] == 32000 and t["selected_alt_source"] == "fms" and t["baro_setting_mb"] == 1012.8 and t["selected_hdg_deg"] == 180.0
    modes = ("autopilot_engaged", "vnav_active", "altitude_hold_mode", "approach_mode", "lnav_engaged")
    assert [t[k] for k in modes] == [True, False, True, False, True]
    assert (t["enhanced_validation"], t["gva"], t["nic_supplement_6"], t["sda"]) == ("valid", 2, 1, 2)
    assert (t["uat_uplink_feedback"], t["mops_rate_exceeded"], t["signal_quality_level"]) == (5, True, 6)
    assert (t["equipment_type"], t["location_id"], t["equipment_instance"], t["report_number"]) == (3, 1234, 2, 1000000)
    assert "on_ground" not in t and "uid" not in t and "track_num" not in t and "simulated" not in t
    assert cat33.hints(t) == {"event": "track"}


def test_a_surface_report_and_two_records_in_one_block():
    data = bytes.fromhex(FLYING + TAXIING)
    first, pos = cat33.decode_record(data, 0)
    second, end = cat33.decode_record(data, pos)
    assert end == len(data) and "on_ground" not in first
    assert second["on_ground"] is True and second["heading_deg"] == 90.0 and second["speed_ms"] == pytest.approx(10 * 1852 / 3600, abs=.001)
    assert second["surface_length_width_code"] == 5 and "vertical_rate_ms" not in second


@pytest.mark.parametrize("flags, name", [((1, 32), "heading_deg"), ((0b11, 31), "true_hdg_deg"), ((0b111, 30), "mag_hdg_deg"),
                                         ((0b101, 30), "mag_track_deg")])
def test_surface_angle_goes_by_its_kind(flags, name):
    t = decode(TAXIING.replace(SURFACE, bits(4, flags, (256, 20), (81, 9))))
    assert [k for k in ("heading_deg", "true_hdg_deg", "mag_hdg_deg", "mag_track_deg") if k in t] == [name] and t[name] == 90.0


def test_the_shortest_report():
    t = decode(MINIMAL)
    assert t["icao24"] == "abcdef" and t["lat_deg"] == 45.0
    assert not {"speed_ms", "squawk", "callsign", "geo_alt_m", "tod_s"} & set(t)


@pytest.mark.parametrize("fields, kind", [(((1, 25),), "anonymous"), (((2, 25),), "reserved"), (((4, 25),), "surface"), (((5, 25),), "fixed_beacon"),
                                          (((1, 28),), "duplicate")])
def test_an_address_that_is_no_icao_address(fields, kind):
    t = decode(MINIMAL.replace(ADDRESS, bits(4, *fields, (0xABCDEF, 1))))
    assert t["addr_type"] == kind and t["icao24_raw"] == "abcdef" and "icao24" not in t
    assert t.get("uid") == (None if kind == "duplicate" else "nonicao-abcdef")     # one marker from report to report, never for a shared address


@pytest.mark.parametrize("item, code, names", [
    (PLACE, "000000000000", ("lat_deg", "lon_deg")),                                             # with NIC and NACp 0: no position
    (PRESSURE, "2000", ("alt_baro_ft", "alt_res")),
    (GEOMETRIC, "8000", ("geo_alt_m",)),
    (AIRBORNE, "0000000000", ("speed_ms", "heading_deg", "vertical_rate_ms", "geo_vr_fpm", "baro_vr_fpm")),
    (MODE3A, bits(2, (0o1234, 1)), ("squawk",)),                                                 # validity bit 0 = invalid
    (IDENT, "000000000000", ("callsign",)),
    (EMITTER + STATUS, bits(1, (8, 3)) + STATUS, ("emitter_category", "emitter_category_str")),
    (ANTENNA, "00", ("gps_offset_lateral_m", "gps_offset_longitudinal_m")),
    (STATE, "0000000000", ("selected_alt_ft", "selected_alt_source", "baro_setting_mb", "selected_hdg_deg", "autopilot_engaged")),
    (TIMES, TIMES[:6] + "7f", ("speed_ms", "heading_deg", "vertical_rate_ms", "velocity_age_s")),
    (TIMES, TIMES[:6] + "83", ("speed_ms", "vertical_rate_ms", "velocity_age_s")),        # sign bit: error condition
])
def test_unavailable_codes_leave_fields_out(item, code, names):
    record = FLYING
    if item == PLACE:
        record = record.replace(QUALITY, "000000")
    assert record.count(item) == 1
    assert not set(names) & set(decode(record.replace(item, code)))


def test_zero_place_with_an_integrity_figure_is_a_place():
    assert decode(MINIMAL.replace(PLACE, "0" * 12))["lat_deg"] == 0.0


def test_no_validation_distance_and_a_terminated_advisory():
    t = decode(FLYING.replace(MODES, bits(2, (7, 14), (127, 3))).replace(RA, bits(6, (0b111, 46), (1, 30))))
    assert "validation_type" not in t and "validation_distance_nm" not in t
    assert t["acas_ra_active"] is False and t["acas_ra_terminated"] is True


def test_the_advisory_bits_follow_bit_48_and_mte():
    assert decode(FLYING)["acas_ra_flags"] == ["corrective", "downward_sense"]
    # no FRN 16; bit 48 = 0, MTE = 1: bits 47 and 43 are "upward correction" and "crossing"
    data = bytes.fromhex("8f8120" + SOURCE + ADDRESS + QUALITY + PLACE + PRESSURE + bits(6, (1, 47), (1, 43), (1, 29)))
    t, _ = cat33.decode_record(data, 0)
    assert t["acas_ra_active"] is True and t["acas_ra_flags"] == ["upward_correction", "crossing"]
    quiet = decode(FLYING.replace(RA, "0" * 12).replace(MODES, bits(2, (7, 14), (127, 3))))
    assert quiet["acas_ra_active"] is False and "acas_ra_flags" not in quiet


def test_an_unusable_velocity_time_drops_surface_angles_too():
    for flags in ((1, 32), (0b11, 31), (0b111, 30), (0b101, 30)):
        record = TAXIING.replace(SURFACE, bits(4, flags, (256, 20), (81, 9))).replace(TIMES, TIMES[:6] + "7f")
        assert not {"speed_ms", "heading_deg", "true_hdg_deg", "mag_hdg_deg", "mag_track_deg"} & set(decode(record))


def test_a_threat_without_a_mode_s_address():
    # TTI 2: Mode C code with the C4 pulse alone (-1200 ft), range n=21, bearing n=16
    t = decode(FLYING.replace(RA, bits(6, (1, 48), (2, 27), (0b0000100000000, 14), (21, 7), (16, 1))))
    assert "threat_icao24" not in t and t["threat_range_nm"] == 2.0 and t["threat_bearing_deg"] == 93.0 and t["threat_alt_ft"] == -1200


@pytest.mark.parametrize("record", [FLYING, TAXIING])
def test_a_cut_record_is_refused(record):
    data = bytes.fromhex(record)
    for cut in range(len(data)):
        with pytest.raises(ValueError):
            cat33.decode_record(data[:cut], 0)


def test_a_latitude_outside_the_earth_is_refused():
    assert "lat_deg" not in decode(MINIMAL.replace(PLACE, bits(6, (0x600000, 25))))
    assert cat33.hints({}) is None
