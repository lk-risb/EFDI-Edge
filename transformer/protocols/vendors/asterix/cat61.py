"""CAT-061 SDPS Session and Service Control messages, edition 1.2 (SUR.ET1.ST05.2000-STD-11-01): what a user of a tracker asks of it and what
it answers. Nothing acts on a request: it is only read. A requested area or selector is no track, so its values stay out of the track fields.

Where the document contradicts itself: the I061/330 text gives CODE as bits 16/12, the figure as all 16 bits; all 16 are kept. Table 2 names
items 090 and 110, which have no description and no place in the UAP. A set spare bit in a presence map of 130, 240 or 380 is refused, since
the length of what it announces is unknown.
"""

from __future__ import annotations

from protocols.vendors.asterix.common import decode_callsign, presence, s16, s32, u16
from protocols.vendors.asterix.items import EXPLICIT, extended, own, read_record, repeated

LABEL = "ASTERIX CAT-61 Ed.1.2"

_MESSAGE = {0x10 + n: name for n, name in enumerate((
    "connection_request", "disconnection_request", "connection_acknowledgement", "connection_rejection", "disconnection_acknowledgement",
    "disconnection_rejection"), 1)}
_MESSAGE.update({0x20 + n: name for n, name in enumerate((
    "service_definition_request", "service_modification_request", "service_suspension_request", "service_resumption_request",
    "service_termination_request", "service_acknowledgement", "service_rejection", "service_report"), 1)})
_MESSAGE[0x2F] = "end_of_batch"


def _number(name, value=lambda raw: int.from_bytes(raw, "big")):
    return lambda track, raw: track.__setitem__(name, value(raw))


def _source(track, raw):
    track["sac"], track["sic"] = raw


def _message(track, raw):
    if raw[0] in _MESSAGE:
        track["msg_type"] = _MESSAGE[raw[0]]


def _area(track, raw):
    if raw[0] < 3:
        raise ValueError("an area of less than three points")
    points = [tuple(s32(raw[k + j:k + j + 4]) * 180.0 / 2**25 for j in (0, 4)) for k in range(1, len(raw), 8)]
    if all(abs(lat) <= 90 and abs(lon) <= 180 for lat, lon in points):       # one point less would be another area
        track["geographical_area"] = [{"lat_deg": round(lat, 6), "lon_deg": round(lon, 6)} for lat, lon in points]


def _limit(name):
    def read(track, raw):
        if -60 <= s16(raw) <= 6000:     # -15 to 1500 FL
            track[name] = s16(raw) / 4
    return read


def _each(name, size, value):
    def read(track, raw):
        if raw[0]:
            track[name] = [value(raw[k:k + size]) for k in range(1, len(raw), size)]
    return read


def _radar(raw):
    return {"sac": raw[0], "sic": raw[1]}


def _selected(name):
    """Bits 8 to 2 of each octet say which FRN of the other category (062 or 063) is wanted."""
    def read(track, raw):
        frns = [7 * i + j + 1 for i, octet in enumerate(raw) for j in range(7) if octet & (0x80 >> j)]
        if frns:
            track[name] = frns
    return read


def _cycle(track, raw):
    word = int.from_bytes(raw, "big")
    out = {"scanning_period_batches": word >> 32 & 63, "batch_period_s": (word >> 28 & 15) / 10, "update_period_s": (word >> 16 & 4095) / 10,
           "extra_delay_s": (word >> 8 & 63) / 10}
    if word >> 38 < 3:
        out["scanning"] = ("no_directive", "by_column", "by_row")[word >> 38]
    if word & 255 != 255:               # 255: no limit
        out["max_flow_kbytes_s"] = word & 255
    track["cyclic_update"] = out


def _three_octet_groups(data, pos):
    pos += 3
    while data[pos - 1] & 1:
        pos += 3
    return pos


def _radar_sync(track, raw):
    out = {"main_radar": _radar(raw), "update_without_plot": bool(raw[2] & 0x80)}
    if len(raw) > 3:
        out["backup_radars"] = [_radar(raw[k:k + 2]) for k in range(3, len(raw), 3)]
    track["radar_sync"] = out


def _take(data, pos, size):
    if pos + size > len(data):
        raise ValueError("compound item is cut")
    return data[pos:pos + size], pos + size


def _fixed(key, size, value):
    def read(data, pos):
        raw, pos = _take(data, pos, size)
        return value(raw), pos
    return key, read


def _many(key, size, value):
    def read(data, pos):
        count, pos = _take(data, pos, 1)
        raw, pos = _take(data, pos, count[0] * size)
        return [v for v in (value(raw[k:k + size]) for k in range(0, len(raw), size)) if v is not None], pos
    return key, read


def _compound(name, *subfields):
    """A two-octet presence map, then the subfields it names. A subfield without a key is merged into the item."""
    def read(track, data, pos):
        present, pos = presence(data, pos, 2)
        out = {}
        for i, is_there in enumerate(present):
            if not is_there:
                continue
            if i >= len(subfields) or subfields[i] is None:
                raise ValueError("{}: a spare subfield".format(name))
            key, reader = subfields[i]
            value, pos = reader(data, pos)
            if key is None:
                out.update(value)
            elif value not in (None, []):
                out[key] = value
        if out:
            track[name] = out
        return pos
    return own, read


def _text(raw):
    text = raw.decode("ascii", "replace").strip("\x00 ")
    return text if text and text.isascii() and text.isprintable() else None


def _code(raw):
    word = u16(raw)                     # four wildcard bits, then the code: a digit that may be anything is shown as x
    return "".join("x" if word & (0x8000 >> i) else digit for i, digit in enumerate("%04o" % (word & 0xFFF)))


_FLAG_BITS = (("combined", 29), ("psr", 28), ("ssr", 27), ("mode_s", 26), ("ads", 25), ("exclude_tentative", 20), ("exclude_spi", 19),
              ("ifr", 15), ("vfr", 14), ("cvfr", 13), ("exclude_military_emergency", 8), ("exclude_military_identification", 7))
_CHOICES = (("reports", 30, ("live", "simulated", "live_and_simulated")),
            ("altitude", 23, ("default", "flight_level_only", "assumed_height_only")),
            ("flight_plan", 21, ("default", "correlated_only", "uncorrelated_only")),
            ("traffic", 16, ("all", "gat", "oat")),
            ("rvsm", 11, ("all", "approved", "exempt", "not_approved")),
            ("iff", 9, ("all", "friendly_only", "unknown_only", "not_replying_only")))


def _categories(raw):
    word = int.from_bytes(raw, "big")   # bit 1 of the document is bit 0 here
    out = {name: bool(word >> bit & 1) for name, bit in _FLAG_BITS}
    for name, shift, names in _CHOICES:
        code = word >> shift & 3
        if code < len(names):
            out[name] = names[code]
    return out


_EVENTS = ((0x80, "track_life"), (0x40, "track_number_change"), (0x10, "flight_plan"), (0x08, "mode3a_change"), (0x04, "correlation"),
           (0x02, "special_code"), (0x01, "mode_of_flight"))


def _one(key, scale):
    return _fixed(key, 1, lambda raw: raw[0] * scale)


def _two(key, value):
    return _fixed(key, 2, lambda raw: value(u16(raw)))


_TRACK_SELECTOR = _compound(
    "track_selector",
    _many("track_numbers", 2, lambda raw: u16(raw) & 0x7FFF),
    _many("icao24", 3, bytes.hex),
    _many("callsigns", 6, lambda raw: decode_callsign(raw) or None),
    _many("mode3a_codes", 2, _code),
    _many("departure_airports", 4, _text),
    _many("destination_airports", 4, _text),
    _many("aircraft_types", 4, _text),
    _many("control_positions", 2, lambda raw: {"centre": raw[0], "position": raw[1]}),
    _fixed("categories", 4, _categories))

_TRIGGERS = _compound(
    "trigger_criteria",
    _fixed("events", 1, lambda raw: [name for bit, name in _EVENTS if raw[0] & bit]),
    None,
    _two("vertical_rate_fpm", lambda n: n * 6.25),
    _one("position_nm", 1 / 64),
    _one("turn_rate_degs", 0.25),
    _one("track_angle_deg", 180 / 256),
    _one("ground_speed_kt", 1),
    _one("acceleration_ms2", 1 / 16),
    _one("altitude_ft", 25),
    _one("factor_k", 0.125),
    _one("refresh_period_s", 1),
    _one("minimal_period_s", 1))

_SENSOR_CRITERIA = _compound(
    "sensor_criteria",
    _fixed(None, 2, lambda raw: {"refresh_period_s": u16(raw)} if 4 <= u16(raw) <= 3600 else {}),
    _fixed("sensor_status_change", 1, lambda raw: bool(raw[0] & 0x80)),
    _two("time_bias_s", lambda n: n / 1000),
    _two("ssr_range_bias_nm", lambda n: n / 128),
    _two("ssr_range_gain", lambda n: n / 1_000_000),
    _two("ssr_azimuth_bias_deg", lambda n: round(n * 360 / 65536, 4)),
    _two("psr_range_bias_nm", lambda n: n / 128),
    _two("psr_range_gain", lambda n: n / 1_000_000),
    _two("psr_azimuth_bias_deg", lambda n: round(n * 360 / 65536, 4)))

ITEMS = (
    (2, _source),                                               # 010
    (1, _message),                                              # 000
    (1, _number("user_id")),                                    # 012
    (1, _number("service_id")),                                 # 015
    (3, _number("tod_s", lambda raw: int.from_bytes(raw, "big") / 128)),        # 020
    (1, _number("batch_number")),                               # 030
    (1, _number("application_version")),                        # 045
    (1, _number("default_volume", lambda raw: "sdps_coverage" if raw[0] & 0x80 else "most_recent")),      # 050
    (repeated(8), _area),                                       # 060
    (2, _limit("lower_limit_fl")),                              # 070
    (2, _limit("upper_limit_fl")),                              # 080
    (repeated(1), _each("connection_report_codes", 1, lambda raw: raw[0])),     # 100
    _TRACK_SELECTOR,                                            # 130
    (extended(1), _selected("selected_track_items")),           # 210
    (5, _cycle),                                                # 220
    (_three_octet_groups, _radar_sync),                         # 230
    _TRIGGERS,                                                  # 240
    (repeated(2), _each("service_report_codes", 2, u16)),       # 330
    (repeated(2), _each("selected_sensors", 2, _radar)),        # 350
    (extended(1), _selected("selected_sensor_items")),          # 360
    (2, _number("sensor_update_period_s")),                     # 370
    _SENSOR_CRITERIA,                                           # 380
    None, None, None, None,
    (EXPLICIT, _number("re_hex", lambda raw: raw[1:].hex())),   # RE
    (EXPLICIT, _number("sp_hex", lambda raw: raw[1:].hex())),   # SP
)


def decode_record(data: bytes, pos: int) -> tuple[dict, int]:
    track: dict = {}
    pos = read_record(data, pos, ITEMS, track)
    return track, pos


def hints(track: dict) -> dict | None:
    return {"event": "message"}
