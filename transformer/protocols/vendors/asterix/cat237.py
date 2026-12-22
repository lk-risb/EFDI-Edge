"""CAT-237 Aeronautical Data Messages, edition 1.2 (EUROCONTROL-SPEC-0149-32): NOTAM, SNOWTAM, ASHTAM, BIRDTAM, METAR/SPECI, minimum QNH.

One message per record, not a track: I237/260 names one message, not a lasting object, so no `uid`. Where the document is unclear:
- I237/180 gives UPPER#VAL the bits 31/17; taken as 15/1, the only free bits.
- The octet numbers in the drawings of the ASHTAM primary subfield and the METAR wind run backwards; the bit numbers count.
- Contaminant depth has 7 bits, though a note speaks of 255.
- "Set to max" in the METAR runway state does not say which maximum: codes in the stated ranges (9, 99) are kept as codes, others left out.
- The previsions call TM1 "at" and TM2 "from"; the note counts: TM1 alone is a time "at", with TM2 they are "from" and "until".
- Temperature is two's complement, so the "negative zero" of the note cannot be told from zero.
"""

from __future__ import annotations

from protocols.vendors.asterix.common import presence, s16, signed_bits, u16
from protocols.vendors.asterix.items import EXPLICIT, extended, own, read_record, repeated

LABEL = "ASTERIX CAT-237 Ed.1.2"
_EPOCH = 1577836800                     # 1 January 2020 00:00 UTC as Unix time
_TYPES = ("error", "notamn", "notamr", "notamc", "checklist", "snowtam", "snowtam_corrected", "ashtam", "ashtam_corrected", "birdtam",
          "metar", "metar_corrected", "speci", "speci_corrected", "minqnh")
_CATEGORIES = ("distress", "urgency", "flight_safety", "aeronautical_information", "administrative")
_NOTAM_FLAGS = ("checklist_traffic", "checklist_purpose", "checklist_scope", "ifr", "vfr", "immediate", "briefing", "flight_operations",
                "miscellaneous", "aerodrome", "enroute", "warning")             # bits 16 down to 5
_SIDES = {1: "left", 2: "right", 3: "centre"}
_CONDITIONS = ("compacted_snow", "dry", "dry_snow", "dry_snow_on_compacted_snow", "dry_snow_on_ice", "frost", "ice", "slush",
               "standing_water", "water_on_compacted_snow", "wet", "wet_ice", "wet_snow", "wet_snow_on_compacted_snow", "wet_snow_on_ice")
_ALERTS = {1: "green", 2: "yellow", 3: "orange", 4: "red"}
_COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
_COVER = {1: "ncd", 2: "skc", 3: "clr", 4: "nsc", 5: "cavok", 6: "few", 7: "sct", 8: "bkn", 9: "ovc", 10: "no_data", 15: "vertical_visibility"}
_FORECASTS = ("nosig", "becmg", "tempo", "snoclo")


def _string(raw: bytes) -> str:
    return raw.decode("ascii", "replace").strip("\x00 ")


def _set(track, name, value):
    if value not in (None, "", [], {}):
        track[name] = value


def _value(name, convert):
    return lambda track, raw: _set(track, name, convert(raw))


def _named(name, names, first=0):
    return lambda track, raw: _set(track, name, names[raw[0] - first] if 0 <= raw[0] - first < len(names) else None)


def _chars(name, head=0):
    return lambda track, raw: _set(track, name, _string(raw[head:]))


def _list(name, size, make, head=1):
    """A counted item: each `size` octets after the count, made into one entry; empty entries are left out."""
    def read(track, raw):
        entries = (make(raw[k:k + size]) for k in range(head, len(raw), size))
        _set(track, name, [entry for entry in entries if entry not in ("", {})])
    return read


def _source(track, raw):
    track["sac"], track["sic"] = raw


def _header(prefix):
    def read(track, raw):
        if u16(raw[:2]) <= 9999:
            track[prefix + "_number"] = u16(raw[:2])
        if raw[2] & 0x80 and raw[2] & 0x7F <= 99:
            track[prefix + "_year"] = raw[2] & 0x7F
        series = chr(raw[3] & 0x7F)
        if raw[3] & 0x80 and "A" <= series <= "Z":
            track[prefix + "_series"] = series
    return read


def _notam_code(raw):
    return "Q" + _string(raw) if _string(raw) else ""


def _flags(track, raw):
    _set(track, "notam_flags", [name for bit, name in enumerate(_NOTAM_FLAGS) if u16(raw) >> (15 - bit) & 1])


def _limits(track, raw, lower, upper):
    for name, word in ((lower, u16(raw[:2])), (upper, u16(raw[2:4]))):
        if word & 0x8000:                   # element populated
            track[name] = signed_bits(word & 0x7FFF, 15) * 25


def _qualifier(track, raw):
    _limits(track, raw, "notam_lower_ft", "notam_upper_ft")
    lat, lon = s16(raw[4:6]), s16(raw[6:8])
    if abs(lat) <= 90 and abs(lon) <= 180:
        track["lat_deg"], track["lon_deg"] = float(lat), float(lon)
        track["radius_km"] = round(u16(raw[8:]) * 0.1852, 3)


def _vertical(track, raw):
    track["limit_reference"] = ("agl", "msl", "geometric", "qnh")[raw[0] >> 6]
    _limits(track, raw[1:], "lower_ft", "upper_ft")


def _time(name):
    return _value(name, lambda raw: _EPOCH + int.from_bytes(raw, "big"))


def _end(track, raw):
    if raw[0] & 0x40:
        track["permanent"] = True
        return
    track["end_unix_s"] = _EPOCH + int.from_bytes(raw[1:], "big")
    if raw[0] & 0x80:
        track["end_estimated"] = True


def _free_text(head):
    def read(track, raw):                   # I237/171 continues I237/170: spaces at the joint stay
        track["text"] = track.get("text", "") + raw[head:].decode("ascii", "replace").strip("\x00")
    return read


def _runway_number(entry, number, side):
    if 1 <= number <= 36:
        entry["runway"] = number
    if side in _SIDES:
        entry["side"] = _SIDES[side]


def _runway(raw):
    word, run = int.from_bytes(raw, "big"), {}
    _runway_number(run, word >> 106 & 63, word >> 104 & 3)
    for third in range(3):
        code, state, cover = (word >> (top - 4 * third) & 15 for top in (100, 88, 76))
        depth = word >> (60 - 8 * third) & 255
        if code & 8 and code & 7 <= 6:
            run["rwycc_{}".format(third + 1)] = code & 7
        if state < len(_CONDITIONS):
            run["condition_{}".format(third + 1)] = _CONDITIONS[state]
        if cover & 8 and cover & 7 <= 3:
            run["coverage_max_pct_{}".format(third + 1)] = (cover & 7) * 25 + 25
        if depth & 0x80:
            run["depth_mm_{}".format(third + 1)] = depth & 0x7F
    width, length, friction = word >> 36 & 255, word >> 20 & 0xFFFF, word >> 7 & 255
    if width & 0x80:
        run["width_m"] = width & 0x7F
    if length & 0x8000:
        run["reduced_length_m"] = length & 0x7FFF
    for bit, name in zip(range(19, 14, -1), ("drifting_snow", "loose_sand", "chemical_treatment", "snow_banks", "snow_banks_adjacent")):
        run[name] = bool(word >> bit & 1)
    if friction & 0x80 and friction & 0x7F <= 100:
        run["friction_coefficient"] = round((friction & 0x7F) * 0.01, 2)
    return run


def _taxiway(raw):
    return {"taxiway": [raw[0], raw[1]], "snow_banks": bool(raw[2] & 0x80), "poor_on_all": bool(raw[2] & 0x40)}


def _apron(raw):
    apron = {}
    if raw[0] & 0x80:
        apron["poor_on_all"] = bool(raw[0] & 0x40)
    _set(apron, "apron", "".join(chr(b & 0x7F) for b in raw[1:] if b & 0x80 and chr(b & 0x7F).isalnum()))
    return apron


def _place(raw):
    lat, lon = signed_bits(raw[0], 8), s16(raw[1:3])
    return [lat, lon] if abs(lat) <= 90 and abs(lon) <= 180 else ""


def _volcano(track, raw):
    if _place(raw):
        track["volcano_lat_deg"], track["volcano_lon_deg"] = _place(raw)


def _navaid_offset(track, raw):
    if u16(raw[:2]) <= 999:
        track["navaid_distance_nm"] = u16(raw[:2])
    if u16(raw[2:]) <= 359:
        track["navaid_direction_deg"] = u16(raw[2:])


def _ash_movement(track, raw):
    _set(track, "ash_movement", "".join(letter for bit, letter in enumerate("NESW") if u16(raw) >> (15 - bit) & 1))
    track["ash_speed_kt"] = u16(raw) & 0x0FFF


def _birds(raw):
    area = {}
    _set(area, "zones", [_string(raw[k:k + 2]) for k in (0, 2, 4) if raw[k:k + 2] != b"\xff\xff" and _string(raw[k:k + 2])])
    if raw[6] <= 8:
        area["intensity"] = raw[6]
    return area


def _wind(track, raw):
    word = u16(raw)
    if word & 0x8000 and 1 <= word >> 8 & 0x7F <= 36:
        track["wind_dir_deg"] = (word >> 8 & 0x7F) * 10
    if word & 0x80:
        track["wind_variable"] = True
    track["wind_speed_kt"] = word & 0x7F


def _wind_range(track, raw):
    for name, value in zip(("wind_dir_from_deg", "wind_dir_to_deg"), raw):
        if 1 <= value <= 36:
            track[name] = value * 10


def _visibility(prefix):
    def read(track, raw):
        if raw[0] <= 250:
            track[prefix + "visibility_m"] = raw[0] * 50
        if 1 <= raw[1] >> 4 <= 8:
            track[prefix + "visibility_dir"] = _COMPASS[(raw[1] >> 4) - 1]
    return read


def _visual_range(raw):
    word, seen = int.from_bytes(raw, "big"), {}
    _runway_number(seen, word >> 18, word >> 16 & 3)
    if word >> 8 & 255 <= 80:
        seen["rvr_m"] = (word >> 8 & 255) * 25
    if word >> 6 & 3:
        seen["tendency"] = ("up", "down", "no_change")[(word >> 6 & 3) - 1]
    seen["exceeded"] = bool(word & 0x20)
    return seen


def _cloud(raw):
    word, cloud = u16(raw), {}
    cover = word >> 12
    _set(cloud, "cover", _COVER.get(cover))
    _set(cloud, "type", {1: "cb", 2: "tcu"}.get(word >> 10 & 3))
    if cover in (6, 7, 8, 9, 15):           # the others have no base
        cloud["base_ft"] = (word & 255) * 100
    return cloud


def _temperature(track, raw):
    track["temp_c"], track["dew_point_c"] = (signed_bits(b, 8) * 0.5 for b in raw)


def _shear(raw):
    word, shear = u16(raw), {}
    _runway_number(shear, word >> 10, word >> 8 & 3)
    if word >> 6 & 3 < 3:
        shear["scope"] = ("runway", "same_direction", "all_runways")[word >> 6 & 3]
    _set(shear, "phase", {1: "takeoff", 2: "landing"}.get(word >> 4 & 3))
    return shear


def _runway_state(raw):
    word, state = int.from_bytes(raw, "big"), {}
    _runway_number(state, word >> 26, word >> 24 & 3)
    for name, shift, mask, top in (("deposit_code", 20, 15, 9), ("extent_code", 16, 15, 9), ("depth_code", 8, 255, 99),
                                   ("friction_code", 0, 255, 99)):
        if word >> shift & mask <= top:
            state[name] = word >> shift & mask
    return state


def _forecast(raw):
    word, out = int.from_bytes(raw, "big"), {}

    def element(shift, width):              # the element populated bit, then the value
        field = word >> shift & ((1 << width) - 1)
        return field & ((1 << (width - 1)) - 1) if field >> (width - 1) else None

    if word >> 117 & 7 < len(_FORECASTS):
        out["type"] = _FORECASTS[word >> 117 & 7]
    first, second = (m if m is not None and 1 <= m <= 1440 else None for m in (element(105, 12), element(93, 12)))
    _set(out, "at_min" if second is None else "from_min", first)
    _set(out, "until_min", second)
    visibility, direction, speed, cover, base = element(80, 9), element(72, 8), element(64, 8), element(59, 5), element(50, 9)
    if visibility is not None and visibility <= 250:
        out["visibility_m"] = visibility * 50
    if direction is not None and 1 <= direction <= 36:
        out["wind_dir_deg"] = direction * 10
    _set(out, "wind_speed_kt", speed)
    _set(out, "cloud_cover", _COVER.get(cover))
    if base is not None:
        out["cloud_base_ft"] = base * 100
    words = (_string((word >> (32 - 16 * k) & 0xFFFF).to_bytes(2, "big")) for k in range(word >> 48 & 3))
    _set(out, "weather", [w for w in words if w])
    return out


def _compound(octets, subitems):
    """A primary subfield of up to `octets` octets, then (length, handler) for each bit set."""
    def read(track, data, pos):
        present, pos = presence(data, pos, octets)
        for index, there in enumerate(present):
            if not there:
                continue
            if index >= len(subitems):
                raise ValueError("spare subfield {} is set".format(index + 1))
            length, handler = subitems[index]
            end = pos + length if isinstance(length, int) else length(data, pos)
            if end > len(data):
                raise ValueError("subfield {} is cut".format(index + 1))
            handler(track, data[pos:end])
            pos = end
        return pos
    return read


def _counted_text(name):
    return repeated(1), _chars(name, 1)


_ASHTAM = (
    _counted_text("fir_name"),                                                      # A
    _counted_text("volcano_name"), _counted_text("volcano_number"),                 # C
    (3, _volcano), _counted_text("navaid"), (4, _navaid_offset),                    # D
    (1, _value("volcano_alert", lambda raw: _ALERTS.get(raw[0]))),                  # E
    (repeated(3), _list("ash_polygon", 3, _place)),                                 # F
    (2, _ash_movement),                                                             # G
    _counted_text("affected_airways"), _counted_text("closed_airways"), _counted_text("information_source"),   # H I J
)
_METAR = (
    (1, _value("report_source", lambda raw: ("manual", "automatic", "automatic_missing", None)[raw[0] >> 6])),
    (2, _wind),
    (2, _wind_range),
    (1, _value("wind_max_kt", lambda raw: raw[0])),
    (2, _visibility("")),
    (2, _visibility("min_")),
    (repeated(3), _list("rvr", 3, _visual_range)),
    (repeated(2), _list("weather", 2, _string)),
    (repeated(2), _list("clouds", 2, _cloud)),
    (2, _temperature),
    (2, _value("qnh_hpa", u16)),
    (repeated(2), _list("recent_weather", 2, _string)),
    (repeated(2), _list("wind_shear", 2, _shear)),
    (2, _value("sea_level_pressure_hpa", lambda raw: round(u16(raw) * 0.1, 1))),
    (repeated(4), _list("runway_states", 4, _runway_state)),
    (repeated(15), _list("forecasts", 15, _forecast)),
)

ITEMS = (
    (2, _source),                                           # 010
    (1, _named("message_type", _TYPES)),                    # 000
    (1, _value("local_id", lambda raw: raw[0])),            # 011
    (1, _value("service_id", lambda raw: raw[0])),          # 015
    (1, _named("message_category", _CATEGORIES)),           # 020
    (extended(1), _value("error_codes", lambda raw: [b >> 1 for b in raw])),            # 030
    (4, _time("filed_unix_s")),                             # 040
    (8, _chars("originator")),                              # 050
    (8, _chars("destination")),                             # 060
    (4, _header("notam")),                                  # 070
    (4, _header("replaced")),                               # 080
    (4, _chars("fir")),                                     # 090
    (4, _value("notam_code", _notam_code)),                 # 100
    (2, _flags),                                            # 110
    (10, _qualifier),                                       # 120
    (repeated(4), _list("locations", 4, _string)),          # 130
    (4, _time("start_unix_s")),                             # 140
    (5, _end),                                              # 150
    (repeated(1), _chars("schedule", 1)),                   # 160
    (repeated(1), _free_text(1)),                           # 170
    (5, _vertical),                                         # 180
    (repeated(14), _list("runways", 14, _runway)),          # 190
    (repeated(1), _chars("friction_method", 1)),            # 195
    (repeated(3), _list("taxiways", 3, _taxiway)),          # 200
    (repeated(5), _list("aprons", 5, _apron)),              # 210
    (own, _compound(2, _ASHTAM)),                           # 220
    (repeated(7), _list("bird_areas", 7, _birds)),          # 230
    (own, _compound(3, _METAR)),                            # 240
    (repeated(2), _list("min_qnh_hpa", 2, u16)),            # 250, by position: each entry is one predefined area
    (8, _chars("message_id")),                              # 260
    (EXPLICIT, _value("special_purpose_hex", lambda raw: raw[1:].hex())),               # SP
    (repeated(1, 2), _free_text(2)),                        # 171
)


def decode_record(data: bytes, pos: int) -> tuple[dict, int]:
    track = {}
    pos = read_record(data, pos, ITEMS, track)
    return track, pos


def hints(track: dict) -> dict | None:
    return {"event": "message"}
