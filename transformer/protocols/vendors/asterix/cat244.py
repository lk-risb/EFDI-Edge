"""CAT-244 Reference Trajectory State Vectors, edition 0.5 (EUROCONTROL SASS-C, working draft): made-up trajectories of a traffic generator.

Every record is `simulated`. Its 24-bit address goes to `icao24_raw`, never `icao24`: a made-up target must not take the marker of a real one.

Readings where the draft contradicts itself or is silent:
- I244/095 says bits 8/2 at 1/8 deg/s with a maximum of 16 deg/s. Only the whole octet reaches 16, and its layout puts the LSB at bit 1.
- I244/080 gives "bits 48-33" for across acceleration: it is 32-17. The profile's "I244/030 Time of Day" is I244/020.
- RE and SP are read with the usual ASTERIX length octet and kept as hex.
"""

from __future__ import annotations

from protocols.vendors.asterix.common import decode_callsign
from protocols.vendors.asterix.items import EXPLICIT, read_record, repeated

LABEL = "ASTERIX CAT-244 Ed.0.5"
_FT, _NM = 0.3048, 1852.0
_EMITTER = {1: "light", 3: "medium", 5: "heavy", 6: "manoeuvrable/high speed", 10: "rotorcraft", 11: "glider", 12: "lighter than air", 13: "UAV",
            14: "space vehicle", 15: "ultralight", 16: "parachutist", 20: "emergency vehicle", 21: "service vehicle", 22: "ground obstruction"}
_PRIORITY = {1: "GENERAL EMERGENCY", 2: "LIFEGUARD/MEDICAL", 3: "MINIMUM FUEL", 4: "NO COMMUNICATIONS", 5: "UNLAWFUL INTERFERENCE"}
_EPU_M = {1: 18520, 2: 7408, 3: 3704, 4: 1852, 5: 926, 6: 556, 7: 185, 8: 93, 9: 30, 10: 10, 11: 3}


def _int(raw, signed=True):
    return int.from_bytes(raw, "big", signed=signed)


def _value(name, convert, signed=True):
    return lambda track, raw: track.__setitem__(name, convert(_int(raw, signed)))


def _trajectory(track, raw):
    track["track_num"] = _int(raw, False)
    track["uid"] = "REFTRAJ-{}".format(track["track_num"])


def _position(track, raw):
    lat, lon = _int(raw[:4]) * 90.0 / 2**31, _int(raw[4:]) * 180.0 / 2**31
    track["lat_deg"], track["lon_deg"] = round(lat, 7), round(lon, 7)


def _air_speed(track, raw):
    word = _int(raw, False)
    if word & 0x8000:
        track["mach"] = round((word & 0x7FFF) * 0.001, 3)
    else:
        track["ias_kt"] = round(word * 3600 / 2**14, 2)


def _rate(name):
    def read(track, raw):
        fpm = _int(raw) * 6.25
        track[name] = fpm
        track.setdefault("vertical_rate_ms", round(fpm * _FT / 60, 3))     # the geometric one comes first
    return read


def _acceleration(track, raw):
    for k, name in enumerate(("along_accel_ms2", "across_accel_ms2", "vaccel_ms2")):
        track[name] = round(_int(raw[2 * k:2 * k + 2]) * 200 / 2**15, 4)


def _profile(track, raw):
    points = []
    for start in range(1, len(raw), 11):
        part = raw[start:start + 11]
        point = {"alt_m": round(_int(part[:2]) * 10 * _FT, 1)}
        lat, lon = (_int(part[k:k + 3]) * 180.0 / 2**23 for k in (2, 5))
        if abs(lat) <= 90:
            point["lat_deg"], point["lon_deg"] = round(lat, 6), round(lon, 6)
        time, change = _int(part[8:10], False), part[10]
        if not time & 0x8000:
            point["time_to_go_min"] = time * 0.125
        if not change & 0x80:
            point["tcp_number"] = change & 0x3F
        point["tcp_compliant"] = not change & 0x40
        points.append(point)
    if points:
        track["trajectory_points"] = points


def _selected(track, raw):
    word = _int(raw, False)
    if not word & 0x8000:
        track["selected_alt_ft"] = ((word ^ 0x4000) - 0x4000) * 25          # 15 bits, two's complement


def _address(track, raw):
    track["icao24_raw"] = raw.hex()


def _mode3a(track, raw):
    word = _int(raw, False)
    if not word & 0x8000:
        track["squawk"] = "{:04o}".format(word & 0x0FFF)


def _callsign(track, raw):
    text = decode_callsign(raw).strip("@ ")
    if text and all(c.isalnum() or c == " " for c in text):
        track["callsign"] = text


def _type(track, raw):
    text = raw.decode("ascii", "replace").strip("\x00 ")
    if text.isascii() and text.isalnum():
        track["aircraft_type"] = text


def _emitter(track, raw):
    if raw[0] in _EMITTER:
        track["emitter_category"], track["emitter_category_str"] = raw[0], _EMITTER[raw[0]]


def _status(track, raw):
    priority = raw[0] - 1               # 1 = no emergency
    if 0 <= priority <= 5:
        track["priority_status"] = priority
        if priority:
            track["emergency_code"], track["emergency_str"] = priority, _PRIORITY[priority]


def _quality(track, raw):
    word = _int(raw, False)
    nac_p, nic = word >> 12, word >> 5 & 15
    if nac_p <= 11:
        track["nac_p"] = nac_p
        if nac_p in _EPU_M:
            track["position_accuracy_m"] = _EPU_M[nac_p]
    if nic <= 11:
        track["nic"] = nic
    track["nic_baro"], track["sil"] = bool(word & 0x10), word >> 2 & 3


def _link(track, raw):
    for mask, name in ((0x80, "es1090_operational"), (0x40, "vdl4_operational"), (0x20, "uat_operational")):
        track[name] = bool(raw[0] & mask)


def _hex(name):
    return lambda track, raw: track.__setitem__(name, raw[1:].hex())


ITEMS = (
    (2, _trajectory),                                                       # 010
    (3, _value("tod_s", lambda v: v / 128.0, False)),                       # 020
    (8, _position),                                                         # 030
    (2, _value("geo_alt_m", lambda v: round(v * 6.25 * _FT, 1))),           # 040
    (2, _value("alt_baro_ft", lambda v: v * 25)),                           # 045, 1/4 FL
    (2, _value("speed_ms", lambda v: round(v * _NM / 2**14, 3), False)),    # 050
    (2, _air_speed),                                                        # 055
    (2, _value("heading_deg", lambda v: round(v * 360 / 65536, 3), False)),  # 060
    (2, _value("mag_hdg_deg", lambda v: round(v * 360 / 65536, 3), False)),  # 065
    (2, _rate("geo_vr_fpm")),                                               # 070
    (2, _rate("baro_vr_fpm")),                                              # 075
    (6, _acceleration),                                                     # 080
    (1, _value("track_angle_rate_degs", lambda v: v / 8)),                  # 095
    (repeated(11), _profile),                                               # 100
    (2, _selected),                                                         # 115
    (3, _address),                                                          # 120
    (2, _mode3a),                                                           # 130
    (6, _callsign),                                                         # 140
    (4, _type),                                                             # 150
    (1, _emitter),                                                          # 160
    (1, _status),                                                           # 170
    (2, _quality),                                                          # 180
    (1, _link),                                                             # 190
    None,
    None,
    None,
    (EXPLICIT, _hex("re_hex")),
    (EXPLICIT, _hex("sp_hex")),
)


def decode_record(data: bytes, pos: int) -> tuple[dict, int]:
    track = {"simulated": True}
    pos = read_record(data, pos, ITEMS, track)
    return track, pos


def hints(track: dict) -> dict | None:
    return {"event": "track"} if "lat_deg" in track else None
