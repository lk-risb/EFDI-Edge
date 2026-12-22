"""CAT-204 Recognised Air Picture, edition 1.0 (V1.0/02.04.2012, COMSOFT): tracks, points, EW data, orders and reports.

Where the document disagrees with itself:
- Lengths: the item descriptions count, not the UAP (which still counts the ages that moved to I204/291): 001 is 3 octets, 090 one, 091 and 092
  two, 093 one, 012 a repetitive item.
- I204/090 "00..73 (octal)" in five bits: first digit three bits, second digit two.
- I204/070: the exercise octet has no "no statement" value (0 is "exercise pending"), and its notes call the main identity "friend" in an exercise
  yet let it be suspect (joker) or hostile (faker). The exercise flag of I204/170 (3 = exercise, 2 = none) decides when it is there. Without it the
  exercise octet counts only when the main identity is friend or assumed friend: otherwise the main identity decides alone and only the octet's
  word is kept (`exercise_identity`). With the flag, hostile is a faker and suspect a joker whatever the octet says. The octet never makes a friend
  of a track whose main identity is not friend, so it never takes away an enemy.
- I204/170 bits 10/9 are "special processing" in the item and "special position identification" (spi) in I204/094: read as spi.

Readings of ours: object status "lost" is no delete. Message 11151 "drop/inhibit drop point" is no delete either (it may mean the opposite).
Orders, reports about other objects and reference points are messages; so is EW data other than a stated fix, because the position of a bearing
may be the sensor's own. A dimension that is not stated is "air" (the picture's name).
"""

from __future__ import annotations

from protocols.vendors.asterix.common import CHARSET_6BIT, decode_bds30, mode1_text, presence, s16, s24, s32
from protocols.vendors.asterix.items import own, read_record, repeated

LABEL = "ASTERIX CAT-204 Ed.1.0"

_MESSAGES = {
    871: "enhanced_surveillance_performance_request", 1191: "order_acknowledgement", 1201: "identification_data_request",
    1202: "mode4_request", 1911: "emergency_point", 1921: "ew_strobe_fix", 1931: "reference_point", 1941: "jep_track", 1951: "land_point",
    2631: "track_number_change", 2691: "visual_sighting", 2891: "track_identity_report", 10181: "mission_to_track_association",
    10521: "change_manual_to_auto", 10541: "engage_inhibit", 10591: "measurement_request", 10611: "discrete_event",
    10631: "lap_rap_track_reference", 11151: "drop_inhibit_drop_point", 11152: "drop_tbm_source", 11161: "control_data",
    11181: "iff_codes_change", 11501: "ppli_notification", 11531: "heartbeat", 11891: "aew_track_identity_report",
}
_NO_OBJECT = frozenset((871, 1191, 1201, 1202, 1931, 2631, 10181, 10521, 10541, 10591, 10611, 10631, 11151, 11152, 11161, 11181, 11531))
_POINTS = frozenset((1911, 1951))
_EW = 1921
_COMMAND_ITEMS = ("order_id", "acknowledgement", "track_filter", "ntn_specified")

_NTN_5BIT = "01234567ABCDEFGHJKLMNPQRSTUVWXYZ"
_STATUS = {1: "creation", 2: "cyclic_update", 3: "event_update", 4: "deletion", 5: "lost"}
_IDENTITY = ("pending", "unknown", "assumed_friend", "friend", "neutral", "suspect", "hostile")
_EXERCISE_IDENTITY = ("pending", "unknown", "assumed_friend", "friend", "neutral", "joker", "faker")
_SIDE = {"assumed_friend": "friendly", "friend": "friendly", "neutral": "neutral", "suspect": "hostile", "hostile": "hostile",
         "joker": "hostile", "faker": "hostile"}
_ENVIRONMENT = {1: "space", 2: "air", 3: "surface", 4: "subsurface", 5: "land"}
_DOMAIN = {"space": "space", "air": "air", "surface": "sea", "subsurface": "sea", "land": "land"}
_OBJECT_TYPE = dict(enumerate(("aop", "fix", "bearing", "point", "detection", "remote_track", "local_track", "synthetic_track", "ppli",
                               "indirect_ppli", "mode_s_adsb_mode5_position"), 1))
_UAV_TYPES = (19, 20)
_MISSILE_TYPES = (13, 37, 38, 39, 41, 42, 43, 44, 45)
_STROBE = ("fix", "aop", "bearing_unspecified", "bearing_esm", "bearing_ecm", "bearing_radio_df", "track", "bearing_unknown")
_ORDERS = ("no_order", "identification_mode4_request", "visual_sighting", "manual_identification_report", "manual_emergency_point_creation",
           "manual_reference_point_creation", "manual_track_creation", "change_manual_to_auto", "engagement_inhibit", "discrete_event",
           "drop_inhibit_drop_point", "drop_tbm_trajectory", "land_point", "manual_ntr_track_creation", "mode5_request", "measurement_request",
           "sensor_settings", "reference_point_associate", "land_point", "change_ntn", "assign_new_ntn", "change_amplifying_data",
           "exchange_basic_data", "track_filter", "single_track_request_type1", "single_track_request_type2", "single_track_request_type3",
           "single_track_request_type4", "sif_request")
_ENGAGEMENT = dict(enumerate(("assigned", "firing", "covering", "intervening", "shadowing", "investigating_interrogating", "broken",
                              "interrupted", "heads_up", "tracking", "effective", "not_effective", "partially_effective", "undefined"), 1))
_WEAPON = dict(enumerate(("surface_to_air_missile", "surface_to_surface_missile", "aircraft", "conventional", "asw_helicopter", "asw_missile",
                          "depth_charge", "torpedo", "asw_fixed_wing_aircraft", "laser", "beam_weapon", "infrared_decoy", "chaff",
                          "spot_jammer", "barrage_jammer", "deception_jammer", "interceptor", "air_to_surface_missile"), 1))
_FLIGHT = ("no_alert_airborne", "no_alert_on_ground", "alert_airborne", "alert_on_ground", "alert_spi", "no_alert_spi")


def _u(raw) -> int:
    return int.from_bytes(raw, "big")


def _number(*names):
    """Unsigned fields of one octet each."""
    return lambda track, raw: track.update(zip(names, raw))


def _code(name, table):
    def read(track, raw):
        if _u(raw) in table:
            track[name] = table[_u(raw)]
    return read


def _kept(name, allowed):
    """The number itself, when it is one of the values that say something."""
    def read(track, raw):
        if _u(raw) in allowed:
            track[name] = _u(raw)
    return read


def _ntn(value: int) -> str:
    """Three octets: 5 + 5 + 3 + 3 + 3 bits of characters, then two bits that are no part of the number."""
    return (_NTN_5BIT[value >> 16 & 31] + _NTN_5BIT[value >> 11 & 31] + "".join(str(value >> shift & 7) for shift in (8, 5, 2)))


def _sac_sic(raw):
    return {"sac": raw[0], "sic": raw[1]}


def _sac_sic_list(name):
    return lambda track, raw: track.__setitem__(name, [_sac_sic(raw[k:k + 2]) for k in range(1, len(raw), 2)])


def _position(prefix, raw, width, scale):
    lat = int.from_bytes(raw[:width], "big", signed=True) * scale
    lon = int.from_bytes(raw[width:], "big", signed=True) * scale
    if abs(lat) <= 90 and abs(lon) <= 180:
        return {prefix + "lat_deg": round(lat, 7), prefix + "lon_deg": round(lon, 7)}
    return {}


def _message(track, raw):
    code = _u(raw)
    if code:
        track["message_type_code"] = code
        if code in _MESSAGES:
            track["message_type"] = _MESSAGES[code]


def _track_number(track, raw):
    number = _u(raw) >> 2 & 0x7FFFF
    if number:                                  # all zero names nothing: it must not make one object of every unnumbered one
        track["nato_track_num"], track["track_num"], track["uid"] = _ntn(_u(raw)), number, "LINK16-TN-{}".format(number)


def _order(track, raw):
    word = _u(raw)
    track["order_is_ack"], track["order_id"] = bool(word >> 47), word & 0xFFFFFFFF
    kind = word >> 32 & 0x7FFF
    if kind < len(_ORDERS):
        track["order_type"] = _ORDERS[kind]


def _time(track, raw):
    if _u(raw):
        seconds = _u(raw) / 1e6
        track["update_time_unix_s"], track["tod_s"] = seconds, round(seconds % 86400, 6)


def _speed(track, raw):
    word = _u(raw)
    if word >> 61 & 1:
        rate = (word >> 44 & 0xFFFF) * 0.125
        track["vertical_rate_ms"] = -rate if word >> 60 & 1 else rate
    mach = word >> 32 & 0xFFF
    if 0 < mach <= 40:                          # no flag of its own: 0 is what a sender without it writes
        track["mach"] = round(mach * 0.1, 1)
    track["heading_deg"] = round((word >> 16 & 0xFFFF) * 360.0 / 65536, 3)
    track["speed_ms"] = round((word & 0xFFFF) * 0.1, 1)


def _identity(track, raw):
    track["_identity_octets"] = raw[0], raw[1]  # resolved with I204/170, which comes later in the record


def _environment(track, raw):
    if raw[0]:
        track["environment_code"] = raw[0]
        if raw[0] in _ENVIRONMENT:
            track["environment"] = _ENVIRONMENT[raw[0]]


def _object_type(track, raw):
    track["self_reported_position"] = bool(raw[0] & 0x80)
    if raw[0] & 0x7F in _OBJECT_TYPE:
        track["object_type"] = _OBJECT_TYPE[raw[0] & 0x7F]


def _strength(track, raw):
    form, high, low = raw
    if form == 0:
        track["strength_min"] = low
    elif form == 1:
        track["strength_max"] = low             # "below max": the maximum is in the MIN octet
    elif form == 2:
        track["strength_min"], track["strength_max"] = low, high
    elif form == 3:
        track["strength_min"] = track["strength_max"] = low


def _size(track, raw):
    form, high, low = raw
    if form == 0:
        track["size_min_km"] = low
    elif form == 1:
        track["size_max_km"] = low
    elif form == 2:
        track["size_min_km"], track["size_max_km"] = low, high


def _mode1(track, raw):
    track["mode1"] = mode1_text(raw[0])


def _octal(name):
    return lambda track, raw: track.__setitem__(name, "{:04o}".format(_u(raw) & 0x0FFF))


def _compound(subfields, octets=1):
    """A primary subfield of up to `octets` octets, then the subfields it names. `subfields`: (length or length function, handler) per
    bit that is not spare."""
    def read(track, data, pos):
        present, pos = presence(data, pos, octets)
        for index, is_there in enumerate(present):
            if not is_there:
                continue
            if index >= len(subfields):
                continue                        # a set spare bit: decoders must not rely on those
            length, handler = subfields[index]
            end = pos + length if isinstance(length, int) else length(data, pos)
            if end > len(data):
                raise ValueError("compound item is cut")
            handler(track, data[pos:end])
            pos = end
        return pos
    return own, read


def _mode5_summary(track, raw):
    for bit, name in enumerate(("interrogation", "id_reply", "data_reply", "m1", "m2", "m3", "mc", "x_pulse")):
        track["mode5_" + name] = bool(raw[0] & 0x80 >> bit)


def _mode5_codes(track, raw):
    word = _u(raw)
    track["mode5_pin"], track["mode5_nat"], track["mode5_mis"] = word >> 16 & 0x3FFF, word >> 8 & 0x1F, word & 0x3F


def _mode5_altitude(track, raw):
    word = _u(raw)
    feet = word & 0x3FFF
    track["mode5_gnss_alt_ft"] = (feet - 0x4000 if feet & 0x2000 else feet) * 25        # LSB 25 ft whatever the resolution bit says
    track["mode5_gnss_alt_res_ft"] = 25 if word & 0x4000 else 100


def _mode5_x_pulses(track, raw):
    names = ((16, "mode5"), (8, "mode_c"), (4, "mode3a"), (2, "mode2"), (1, "mode1"))
    track["mode5_x_pulses"] = [name for bit, name in names if raw[0] & bit]


_MODE5 = (
    (1, _mode5_summary),
    (4, _mode5_codes),
    (6, lambda track, raw: track.update(_position("mode5_", raw, 3, 180.0 / 2**23))),
    (2, _mode5_altitude),
    (2, _octal("mode1_extended")),
    (2, lambda track, raw: track.__setitem__("mode5_time_offset_s", s16(raw) / 1e6)),
    (1, _mode5_x_pulses),
)


def _callsign_text(raw) -> str:
    text = "".join(CHARSET_6BIT[_u(raw) >> shift & 63] for shift in range(42, -1, -6)).strip()
    return text if text.replace(" ", "").isalnum() else ""


def _aircraft_address(track, raw):
    if _u(raw):
        track["icao24"] = raw.hex()


def _aircraft_callsign(track, raw):
    if _callsign_text(raw):
        track["callsign"], track["callsign_source"] = _callsign_text(raw), "aircraft"


def _communications(track, raw):
    word = _u(raw)
    com, status = word >> 13, word >> 10 & 7
    if com <= 4:
        track["com_capability"] = com
    if status < len(_FLIGHT):
        track["flight_status"] = _FLIGHT[status]
        if status < 4:
            track["on_ground"] = bool(status & 1)
        else:
            track["spi"] = True
    track["specific_service_capable"], track["altitude_25ft"], track["aircraft_id_capable"] = (bool(word & bit) for bit in (0x80, 0x40, 0x20))
    track["bds10_bit16"], track["bds10_bits_37_40"] = word >> 4 & 1, word & 15


def _acas(track, raw):
    if _u(raw):
        track["acas_report_hex"] = raw.hex()
        track.update(decode_bds30(raw))


def _aircraft_position(track, raw):
    track.update(_position("aircraft_", raw, 3, 180.0 / 2**23))


def _geometric_altitude(track, raw):
    feet = s16(raw) * 6.25
    if -1500 <= feet <= 150000:
        track["geo_alt_m"] = round(feet * 0.3048, 1)


def _mb_data(track, raw):
    track["mode_s_mb_data"] = [{"bds": "{:X},{:X}".format(raw[k + 7] >> 4, raw[k + 7] & 15), "data": raw[k:k + 7].hex()}
                               for k in range(1, len(raw), 8)]


_AIRCRAFT = ((3, _aircraft_address), (6, _aircraft_callsign), (2, _communications), (7, _acas), (6, _aircraft_position),
             (2, _geometric_altitude), (repeated(8), _mb_data))

_SECONDARY = (
    (1, _code("platform_confidence", {1: "certain", 2: "probable", 3: "possible", 4: "low"})),
    (1, _kept("platform_activity_code", frozenset(range(1, 75)) | frozenset(range(115, 127)))),
    (1, _kept("platform_type_code", range(1, 48))),
    (2, _kept("specific_type_code", range(1, 65536))),
    (1, _kept("nationality_code", frozenset(range(1, 126)) - {29, 54})),
)


def _age(name):
    return 1, lambda track, raw: track.setdefault("track_ages_s", {}).__setitem__(name, raw[0] * 0.25)


_AGES = tuple(map(_age, ("update", "amsl", "iff1", "iff2", "iff3", "iff4", "iffc", "com", "acas", "position", "geo_alt", "mb")))


def _indicators(track, raw):
    word = _u(raw)
    silent = [name for bit, name in ((27, "iffc"), (26, "iff3"), (25, "iff2"), (24, "iff1")) if word >> bit & 1]
    if silent:
        track["iff_no_reply"] = silent

    def two(shift):
        return word >> shift & 3

    for name, shift in (("c2", 20), ("jammed", 18), ("emergency", 16), ("special_interest", 10), ("spi", 8), ("ppli_track_number", 4),
                        ("simulated", 2), ("force_tell", 0)):
        if two(shift) >= 2:
            track[name] = two(shift) == 3
    if two(16) == 2:
        track["emergency_terminated"] = True
    for name, shift, words in (("field_monitor", 22, {2: "no_field_monitor", 3: "field_monitor"}),
                               ("engagement_control", 14, {2: "permissible", 3: "inhibit"}),
                               ("ppli_sif", 6, {1: "none", 2: "iff2", 3: "iff1_iff2_iff3"})):
        if two(shift) in words:
            track[name] = words[two(shift)]
    track["_exercise_flag"] = two(12)


def _engagements(track, raw):
    out = []
    for k in range(1, len(raw), 12):
        word = _u(raw[k:k + 12])
        entry = {"role": "target" if word >> 91 & 1 else "resource"}
        number = (word >> 16 & (1 << 72) - 1).to_bytes(9, "big").decode("ascii", "replace").strip("\0 ")
        if number:
            entry["track_number"] = number
        for name, value, table in (("environment", word >> 92 & 7, _ENVIRONMENT), ("status", word >> 8 & 255, _ENGAGEMENT),
                                   ("type", word >> 88 & 7, dict(enumerate(("track", "point", "sad", "detection", "undefined")))),
                                   ("weapon", word & 255, _WEAPON)):
            if value in table:
                entry[name] = table[value]
        out.append(entry)
    track["engagements"] = out


def _target_identification(track, raw):
    text = _callsign_text(raw[1:])
    if not text:
        return
    track["target_identification"] = text
    if raw[0] >> 6 in (1, 2):
        track["target_identification_source"] = ("flight_plan", "operator")[(raw[0] >> 6) - 1]
    if "callsign" not in track:
        track["callsign"], track["callsign_source"] = text, track.get("target_identification_source", "unstated")


def _strobe(track, raw):
    head, reach, bearing, width, rate, elevation = (raw[k:k + 2] for k in range(0, 12, 2))
    head = _u(head)
    track["strobe_simulated"] = bool(head & 0x100)
    if head & 0x100:
        track["simulated"] = True
    track["strobe_type"] = _STROBE[head >> 5 & 7]
    track["strobe_origin"] = "position" if head & 0x10 else "track_number"
    if head & 15:
        track["strobe_accuracy_code"] = head & 15
    if _u(reach):
        track["strobe_range_km"] = round(_u(reach) * 500.0 / 65536, 3)
    track["strobe_bearing_deg"] = round(_u(bearing) * 360.0 / 65536, 3)
    track["strobe_width_deg"] = round(_u(width) * 360.0 / 65536, 3)
    track["strobe_rate_degs"] = round(s16(rate) * 360.0 / 32768, 3)
    track["strobe_elevation_deg"] = round(s16(elevation) * 180.0 / 32768, 3)


def _filter(track, raw):
    names = ("stop", "suppress", "by_ntn", "by_identity", "raid_tape_target")
    track["track_filter"] = {name: bool(raw[0] & 0x80 >> bit) for bit, name in enumerate(names)}


def _ntn_extents(data: bytes, pos: int) -> int:
    pos += 3
    while data[pos - 1] & 1:
        pos += 3
    return pos


ITEMS = (
    (2, _number("sac", "sic")),                                                 # 010
    (repeated(2), _sac_sic_list("destinations")),                               # 012
    (2, _message),                                                              # 000
    (3, _track_number),                                                         # 001
    (6, _order),                                                                # 700
    (2, _kept("rap_object_id", range(1, 4001))),                                # 003
    (1, _code("object_status", _STATUS)),                                       # 260
    (8, _time),                                                                 # 280
    (8, lambda track, raw: track.update(_position("", raw, 4, 180.0 / 2**30))),     # 020
    (1, _kept("track_quality", range(16))),                                     # 030
    (8, _speed),                                                                # 060
    (2, _identity),                                                             # 070
    (1, _environment),                                                          # 080
    (4, lambda track, raw: track.__setitem__("alt_m", s32(raw))),               # 040 above mean sea level
    _compound(_AGES, 2),                                                        # 291
    (2, lambda track, raw: track.__setitem__("alt_baro_ft", s16(raw) * 25)),    # 050
    (1, _object_type),                                                          # 081
    (1, _code("track_mode", {1: "manual", 2: "auto", 3: "manual_tracking"})),   # 082
    (1, _code("detection_kind", {1: "active", 2: "passive"})),                  # 083
    (3, _strength),                                                             # 084
    (1, _mode1),                                                                # 090
    (2, _octal("mode2")),                                                       # 091
    (2, _octal("squawk")),                                                      # 092
    (1, _code("iff4", {1: "interrogating", 2: "invalid_response", 3: "valid_response", 4: "no_reply"})),      # 093
    _compound(_MODE5),                                                          # 094
    _compound(_AIRCRAFT),                                                       # 101
    _compound(_SECONDARY),                                                      # 130
    (4, _indicators),                                                           # 170
    (repeated(12), _engagements),                                               # 620
    (7, _target_identification),                                                # 245
    (repeated(2), _sac_sic_list("sensors")),                                    # 630
    (1, _code("resource_availability", dict(enumerate(("available", "unavailable", "assigned", "unassigned", "assigned_and_available",
                                                       "unassigned_and_unavailable", "mission_completed"), 1)))),             # 690
    (3, _size),                                                                 # 085
    (12, _strobe),                                                              # 400
    (1, _code("acknowledgement", dict(enumerate(("not_required", "acknowledge_receipt", "receipt_acknowledged"))))),     # 710
    (1, _filter),                                                               # 720
    (_ntn_extents, lambda track, raw: track.__setitem__("ntn_specified", [_ntn(_u(raw[k:k + 3])) for k in range(0, len(raw), 3)])),   # 730
    (2, lambda track, raw: track.update(zip(("relayed_sac", "relayed_sic"), raw))),                                                   # 740
    None, None, None, None,
)


def _resolve_identity(track: dict) -> None:
    """I204/070 with the exercise flag of I204/170. The words and sides follow cot.py: a joker or faker is one of ours playing the enemy, drawn
    as the enemy with `exercise` set."""
    flag = track.pop("_exercise_flag", 0)
    octets = track.pop("_identity_octets", None)
    if flag == 3:
        track["exercise"] = True
    if octets is None:
        return
    played, main = octets
    word = _IDENTITY[main] if main < len(_IDENTITY) else None
    if word:
        track["primary_identity"] = word
    said = _EXERCISE_IDENTITY[played] if played and played < len(_EXERCISE_IDENTITY) else None
    if flag == 3 and played == 0:
        said = "pending"
    if said:
        track["exercise_identity"] = said
    if flag == 3 or (said and flag != 2 and main in (2, 3)):
        track["exercise"] = True
        chosen = {"suspect": "joker", "hostile": "faker"}.get(word) if flag == 3 else None
        chosen = chosen or said
        if _SIDE.get(chosen) == "friendly" and main not in (2, 3):
            chosen = word
        word = chosen
    if word:
        track["identity"] = word
    track["affiliation"] = _SIDE.get(word, "unknown")


def _is_message(track: dict) -> bool:
    """An order, a report about something else, or EW data that does not say where the emitter is."""
    code = track.get("message_type_code")
    if code in _NO_OBJECT or any(name in track for name in _COMMAND_ITEMS):
        return True
    kind, strobe = track.get("object_type"), track.get("strobe_type")
    if code == _EW or strobe or kind in ("aop", "fix", "bearing"):
        fix = (kind == "fix" and strobe in (None, "fix")) or (strobe == "fix" and kind in (None, "fix"))
        return not fix
    return False


def decode_record(data: bytes, pos: int) -> tuple[dict, int]:
    track: dict = {}
    pos = read_record(data, pos, ITEMS, track)
    _resolve_identity(track)
    if "track_num" not in track and "rap_object_id" in track:
        track["track_num"] = track["rap_object_id"]
    if track.get("object_status") == "deletion" and not _is_message(track):
        track["_delete"] = True
    return track, pos


def hints(track: dict) -> dict | None:
    if _is_message(track) or not ("lat_deg" in track or track.get("_delete")):
        return {"event": "message"}
    code, kind = track.get("message_type_code"), track.get("object_type")
    point = code in _POINTS or kind == "point"
    ew = code == _EW or "strobe_type" in track or kind == "fix"
    stated = track.get("environment")
    if "environment_code" in track:
        domain = _DOMAIN.get(stated, "land")        # a dimension we do not know is never an aircraft
    else:
        domain = "land" if point or ew else "air"
    affil = track.get("affiliation", "unknown")
    entity = {"air": "aircraft", "sea": "vessel", "space": "satellite", "land": "unit"}[domain]
    if point or ew or stated == "subsurface":
        entity = "unit"
    elif domain == "air" and stated == "air":       # the platform table is the one of the air only when the air is stated
        if track.get("platform_type_code") in _UAV_TYPES:
            entity = "uav"
        elif track.get("platform_type_code") in _MISSILE_TYPES:
            entity = "missile" if affil == "hostile" else "unit"
    return {"event": "track", "domain": domain, "affil": affil, "entity": entity}
