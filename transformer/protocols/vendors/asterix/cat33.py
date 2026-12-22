"""CAT-033 ADS-B Reports, edition 1.1 (FAA, SPEC-0149-12): one target report, without the BSDU envelope and its CRC.

Readings where the document leaves a choice:
- FRN 4: the velocity time sign bit marks an error (note 1; the "space based" column of its table reads it as a negative time): velocity is dropped.
- FRN 18: the text says nanoseconds, the table 2/2^31 s. The table's range fits, so the table counts.
- FRN 10: A/V length and width code is kept as the code.
- FRN 5 bit 29 is a radio interference flag, not a test target. FRN 6 bit 10 (service in test mode) sets `test_target`.
- FRN 13 numbers are translated to the numbers and names of CAT-021.
"""

from __future__ import annotations

import math

from protocols.vendors.asterix.common import decode_bds30, decode_callsign, gillham_to_ft, signed_bits
from protocols.vendors.asterix.items import read_record

LABEL = "ASTERIX CAT-33 Ed.1.1"
_FT, _KT = 0.3048, 1852.0 / 3600.0
_SV = ("en_route", "oceanic", "terminal", "oceanic_low_update", "en_route_high_update", "oceanic_high_update", "surface", "reserved")
_ADDRESS = ("icao24", "anonymous", "reserved", "reserved", "surface", "fixed_beacon", "reserved", "reserved")
_SEPARATION = {(0, 1): "terminal", (0, 0): "en_route", (1, 0): "oceanic", (1, 1): "none"}           # (bit 11, bit 9)
_EMITTER = {1: (1, "light"), 2: (2, "small"), 3: (3, "medium"), 4: (4, "high vortex large"), 5: (5, "heavy"), 6: (6, "manoeuvrable/high speed"),
            7: (10, "rotorcraft"), 9: (11, "glider"), 10: (12, "lighter than air"), 11: (16, "parachutist"), 12: (15, "ultralight"),
            14: (13, "UAV"), 15: (14, "space vehicle"), 17: (20, "emergency vehicle"), 18: (21, "service vehicle"),
            19: (22, "ground obstruction"), 20: (23, "cluster obstacle"), 21: (24, "line obstacle")}
_PRIORITY = {1: "GENERAL EMERGENCY", 2: "LIFEGUARD/MEDICAL", 3: "MINIMUM FUEL", 4: "NO COMMUNICATIONS", 5: "UNLAWFUL INTERFERENCE",
             6: "DOWNED AIRCRAFT"}
_EPU_M = {1: 18520, 2: 7408, 3: 3704, 4: 1852, 5: 926, 6: 556, 7: 185, 8: 93, 9: 30, 10: 10, 11: 3}
_VALIDATION = ("tdoa", "ranging", "external_reference", "single_report_tdoa", "single_report_kinematic", "single_report_geospatial",
               "space_based_tdoa_kinematic")
_ARA_ONE = ("corrective", "downward_sense", "increased_rate", "sense_reversal", "altitude_crossing", "positive")                 # ARA bits 47..42
_ARA_MANY = ("upward_correction", "positive_climb", "downward_correction", "positive_descend", "crossing", "sense_reversal")     # bit 48 = 0, MTE
_RAC = ("do_not_pass_below", "do_not_pass_above", "do_not_turn_left", "do_not_turn_right")


def _bits(word, high, low):
    """Bits `high`..`low` of an item, numbered as the document does (1 = last bit)."""
    return word >> (low - 1) & (1 << (high - low + 1)) - 1


def _number(handler):
    return lambda track, raw: handler(track, int.from_bytes(raw, "big"))


def _source(track, raw):
    track["sac"], track["sic"] = raw


def _version(track, w):
    if _bits(w, 5, 1):
        track["version_number"], track["version_experimental"] = _bits(w, 5, 1), bool(_bits(w, 6, 6))


def _link(track, w):
    if not _bits(w, 8, 8):
        track["link_version"] = _bits(w, 7, 5)
    if _bits(w, 4, 3) in (1, 2):
        track["link_technology"] = "1090es" if _bits(w, 4, 4) else "uat"


def _times(track, w):
    track["tod_s"] = (w >> 8) / 128.0
    if _bits(w, 8, 8) or _bits(w, 7, 1) == 127:
        track["_no_velocity"] = True
    else:
        track["velocity_age_s"] = round(_bits(w, 7, 1) * 0.1, 1)


def _address(track, w):
    track["target_sv_type"] = _SV[_bits(w, 32, 30)]
    if _bits(w, 29, 29):
        track["rfi_area"] = True
    qualifier, duplicate = _bits(w, 27, 25), _bits(w, 28, 28)
    if duplicate:
        track["duplicate_address"] = True
    track["addr_type"] = "duplicate" if duplicate and not qualifier else _ADDRESS[qualifier]
    address = "{:06x}".format(_bits(w, 24, 1))
    track["icao24" if track["addr_type"] == "icao24" else "icao24_raw"] = address
    if qualifier and not duplicate and address not in ("000000", "ffffff"):
        track["uid"] = "nonicao-" + address             # as identity.py names it: one object from report to report


def _quality(track, w):
    track["utc_coupled"], track["sil_per_sample"], track["sil"] = bool(_bits(w, 24, 24)), bool(_bits(w, 19, 19)), _bits(w, 18, 17)
    if _bits(w, 23, 20) <= 11:
        track["nic"] = _bits(w, 23, 20)
    if _bits(w, 16, 16) and _bits(w, 15, 12) <= 11:
        track["nac_p"] = _bits(w, 15, 12)
        if track["nac_p"] in _EPU_M:
            track["position_accuracy_m"] = _EPU_M[track["nac_p"]]
    track["separation_threshold"] = _SEPARATION[_bits(w, 11, 11), _bits(w, 9, 9)]
    if _bits(w, 10, 10):
        track["test_target"] = True
    if _bits(w, 8, 7) == 1:
        track["independent_position_check_failed"] = True
    elif _bits(w, 8, 7) == 3:
        track["position_validated"] = True
    if _bits(w, 6, 6) and _bits(w, 5, 3) <= 4:
        track["nac_v"] = _bits(w, 5, 3)
    if _bits(w, 2, 1) <= 1:
        track["nic_baro"] = bool(_bits(w, 2, 1))


def _position(track, raw):
    lat, lon = (int.from_bytes(raw[k:k + 3], "big", signed=True) * 180.0 / 2**23 for k in (0, 3))
    unavailable = lat == lon == 0 and not track.get("nic") and not track.get("nac_p")
    if abs(lat) <= 90 and not unavailable:
        track["lat_deg"], track["lon_deg"] = round(lat, 7), round(lon, 7)


def _pressure(track, w):
    if _bits(w, 14, 1) == 0x2000:
        return
    track["alt_baro_ft"] = signed_bits(_bits(w, 14, 1), 14) * 25
    if _bits(w, 16, 15) < 3:
        track["alt_res"] = ("unknown", "100ft", "25ft")[_bits(w, 16, 15)]


def _airborne(track, w):
    step = 2.0 if _bits(w, 38, 38) else 0.25
    south, north = _bits(w, 37, 37), _bits(w, 36, 25)
    west, east = _bits(w, 24, 24), _bits(w, 23, 12)
    if north and east:                  # 0 = no information, 1 = zero
        north, east = (north - 1) * step * (-1 if south else 1), (east - 1) * step * (-1 if west else 1)
        track["speed_ms"] = round(math.hypot(north, east) * _KT, 3)
        if north or east:
            track["heading_deg"] = round(math.degrees(math.atan2(east, north)) % 360, 2)
        if max(_bits(w, 36, 25), _bits(w, 23, 12)) == 4095:
            track["ground_speed_range_exceeded"] = True
    rate = _bits(w, 10, 1)
    if rate:
        fpm = (rate - 1) * (-32 if _bits(w, 11, 11) else 32)
        track["baro_vr_fpm" if _bits(w, 39, 39) else "geo_vr_fpm"] = fpm
        track["vertical_rate_ms"] = round(fpm * _FT / 60, 3)
        if rate == 1023:
            track["vertical_rate_range_exceeded"] = True


def _surface(track, w):
    track["on_ground"] = True
    if _bits(w, 32, 32):
        heading, magnetic = _bits(w, 31, 31), _bits(w, 30, 30)
        name = (("heading_deg", "mag_track_deg"), ("true_hdg_deg", "mag_hdg_deg"))[heading][magnetic]
        track[name] = round(_bits(w, 29, 20) * 360 / 1024, 3)
    speed = _bits(w, 19, 9)
    if speed:
        track["speed_ms"] = round((speed - 1) * 0.125 * _KT, 3)
        if speed == 2047:
            track["ground_speed_range_exceeded"] = True
    if _bits(w, 8, 5):
        track["surface_length_width_code"] = _bits(w, 8, 5)


def _mode3a(track, w):
    if _bits(w, 13, 13):
        track["squawk"] = "{:04o}".format(_bits(w, 12, 1))


def _callsign(track, raw):
    text = decode_callsign(raw).strip("@ ")
    if text and all(c.isalnum() or c == " " for c in text):     # an unavailable or illegal character inside: not the name
        track["callsign"] = text


def _emitter(track, w):
    if w >> 2 in _EMITTER:
        track["emitter_category"], track["emitter_category_str"] = _EMITTER[w >> 2]


def _status(track, w):
    surveillance, priority = _bits(w, 6, 5), _bits(w, 4, 1)
    if _bits(w, 7, 7) or surveillance == 3:
        track["spi"] = True
    if surveillance in (1, 2):
        track["alert"] = "permanent" if surveillance == 1 else "temporary"
    if priority <= 6:
        track["priority_status"] = priority
        if priority:
            track["emergency_code"], track["emergency_str"] = priority, _PRIORITY[priority]


def _geometric(track, raw):
    if raw != b"\x80\x00":
        track["geo_alt_m"] = round(int.from_bytes(raw, "big", signed=True) * 6.25 * _FT, 1)


def _modes(track, w):
    if _bits(w, 16, 14) < 7:
        track["validation_type"] = _VALIDATION[_bits(w, 16, 14)]
    track["single_antenna"], track["uat_in"], track["es1090_in"], track["tcas_operational"] = (bool(_bits(w, n, n)) for n in (13, 12, 11, 10))
    if _bits(w, 9, 3) != 127:
        track["validation_distance_nm"] = round(_bits(w, 9, 3) * 0.04, 2)
    if _bits(w, 2, 2):
        track["ident_switch"] = track["spi"] = True
    track["acas_ra_active"] = bool(_bits(w, 1, 1))


def _advisory(track, raw):
    """The message of BDS 3,0 without its register number."""
    w = int.from_bytes(raw, "big")
    out = decode_bds30(b"\x30" + raw)
    track.update(out)
    single, multiple = _bits(w, 48, 48), _bits(w, 29, 29)
    if _bits(w, 30, 30):
        track["acas_ra_active"], track["acas_ra_terminated"] = False, True
    elif single or multiple:
        track["acas_ra_active"] = True
    if single or multiple:
        flags = [name for n, name in zip(range(47, 41, -1), _ARA_ONE if single else _ARA_MANY) if _bits(w, n, n)]
        if flags:
            track["acas_ra_flags"] = flags
    track["acas_ra_hex"] = "30" + raw.hex()
    track["acas_multi_threat"] = bool(multiple)
    complements = [name for n, name in zip((34, 33, 32, 31), _RAC) if _bits(w, n, n)]
    if complements:
        track["acas_rac"] = complements
    kind = _bits(w, 28, 27)
    if kind == 1:
        track["threat_icao24"] = "{:06x}".format(_bits(w, 26, 3))
    elif kind == 2:
        code, distance, bearing = _bits(w, 26, 14), _bits(w, 13, 7), _bits(w, 6, 1)
        height = gillham_to_ft(code >> 7 << 6 | code & 63)      # without the X pulse in the middle
        if height is not None:
            track["threat_alt_ft"] = height
        if distance:
            track["threat_range_nm"] = (distance - 1) / 10
        if 1 <= bearing <= 60:
            track["threat_bearing_deg"] = 6.0 * bearing - 3     # middle of the 6 degree sector


def _reception(track, w):
    track["tomr_fraction_s"] = round(_bits(w, 31, 1) * 2 / 2**31 * (-1 if _bits(w, 32, 32) else 1), 9)


def _antenna(track, w):
    side, along = _bits(w, 7, 6), _bits(w, 5, 1)
    if side or _bits(w, 8, 8):
        track["gps_offset_lateral_m"] = side * (2 if _bits(w, 8, 8) else -2)
    if along == 1:
        track["position_offset_applied"] = True
    elif along:
        track["gps_offset_longitudinal_m"] = (along - 1) * 2


def _state(track, w):
    if _bits(w, 39, 29):
        track["selected_alt_ft"] = (_bits(w, 39, 29) - 1) * 32
        track["selected_alt_source"] = "fms" if _bits(w, 40, 40) else "mcp_fcu"
    if _bits(w, 28, 20):
        track["baro_setting_mb"] = round((_bits(w, 28, 20) - 1) * 0.8 + 800, 1)
    if _bits(w, 19, 19):
        track["selected_hdg_deg"] = round(_bits(w, 18, 10) * 360 / 512, 3)
    if _bits(w, 9, 9):
        for n, name in zip((8, 7, 6, 5, 4), ("autopilot_engaged", "vnav_active", "altitude_hold_mode", "approach_mode", "lnav_engaged")):
            track[name] = bool(_bits(w, n, n))


def _data_quality(track, w):
    if _bits(w, 16, 15):
        track["enhanced_validation"] = ("invalid", "unknown", "valid")[_bits(w, 16, 15) - 1]
    if _bits(w, 14, 13) in (1, 2):
        track["gva"] = _bits(w, 14, 13)
    if _bits(w, 12, 11) < 3:
        track["nic_supplement_6"] = _bits(w, 12, 11)
    track["sda"], track["uat_uplink_feedback"] = _bits(w, 10, 9), _bits(w, 7, 5)
    track["mops_rate_exceeded"], track["signal_quality_level"] = bool(_bits(w, 4, 4)), _bits(w, 3, 1)


def _qualifier(track, w):
    track["equipment_type"], track["location_id"], track["equipment_instance"] = _bits(w, 21, 17), _bits(w, 16, 5), _bits(w, 4, 1)


def _report(track, w):
    track["report_number"] = w


ITEMS = (
    (2, _source),
    (1, _number(_version)),
    (1, _number(_link)),
    (4, _number(_times)),
    (4, _number(_address)),
    (3, _number(_quality)),
    (6, _position),
    (2, _number(_pressure)),
    (5, _number(_airborne)),
    (4, _number(_surface)),
    (2, _number(_mode3a)),
    (6, _callsign),
    (1, _number(_emitter)),
    (1, _number(_status)),
    (2, _geometric),
    (2, _number(_modes)),
    (6, _advisory),
    (4, _number(_reception)),
    (1, _number(_antenna)),
    (5, _number(_state)),
    (2, _number(_data_quality)),
    (3, _number(_qualifier)),
    (3, _number(_report)),
    (3, None),                  # time of origination: all bits reserved
)


def decode_record(data: bytes, pos: int) -> tuple[dict, int]:
    track: dict = {}
    pos = read_record(data, pos, ITEMS, track)
    if track.pop("_no_velocity", False):
        for name in ("speed_ms", "heading_deg", "vertical_rate_ms", "geo_vr_fpm", "baro_vr_fpm", "ground_speed_range_exceeded",
                     "vertical_rate_range_exceeded",
                     "true_hdg_deg", "mag_hdg_deg", "mag_track_deg"):
            track.pop(name, None)
    return track, pos


def hints(track: dict) -> dict | None:
    return {"event": "track"} if "lat_deg" in track else None
