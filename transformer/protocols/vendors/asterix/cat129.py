"""CAT-129 UAS Identification Reports, edition 1.2 (EUROCONTROL-SPEC-0149-29).

What a drone says of itself (remote identification), sent by the drone or by the receiver that heard it: maker, model, serial number, place,
height and speed. A statement, not a measurement: the route gives it no `kind`, so it is never joined to a radar track by place.

Where the item text and the UAP disagree the UAP counts: I129/120 is one octet, I129/220 is the first item of the third FSPEC octet.
"""

from __future__ import annotations

import math

from protocols.vendors.asterix.common import s24, s32, signed_bits, u16
from protocols.vendors.asterix.items import EXPLICIT, read_record

LABEL = "ASTERIX CAT-129 Ed.1.2"
_CATEGORY = {1: "open", 2: "specific", 3: "certified"}
_R95 = 2.0789                           # 95 % radius of a circular error whose 50 % radius is 1


def _source(track, raw):
    track["sac"], track["sic"] = raw


def _destination(track, raw):
    track["dest_sac"], track["dest_sic"] = raw


def _text(name):
    def read(track, raw):
        text = raw.decode("ascii", "replace").strip("\x00 ")
        if text:
            track[name] = text if text.isascii() and text.isprintable() else raw.hex()
    return read


def _time(track, raw):
    track["tod_s"] = int.from_bytes(raw, "big") / 128.0


def _position(track, raw):
    lat, lon = (s32(raw[k:k + 4]) * 180.0 / 2**30 for k in (0, 4))
    if abs(lat) <= 90 and abs(lon) <= 180:
        track["lat_deg"], track["lon_deg"] = round(lat, 7), round(lon, 7)


def _height(name):
    return lambda track, raw: track.__setitem__(name, round(s24(raw) * 0.1, 1))


def _accuracy(track, raw):
    if u16(raw):                        # the 50 % radius in metres; 0 = unknown or more than 255 m
        track["gnss_cep50_m"], track["position_accuracy_m"] = u16(raw), round(u16(raw) * _R95, 1)


def _risk(track, raw):
    if raw[0] >> 6:                     # category unknown: the rest says nothing either (0 would read as class 1)
        track["uas_category"] = _CATEGORY[raw[0] >> 6]
        track["air_risk_class"] = (raw[0] >> 4 & 3) + 1
        track["airspace_encounter_category"] = raw[0] & 15


def _velocity(track, raw):
    word = int.from_bytes(raw, "big")
    east, north = signed_bits(word >> 20, 20) * 0.01, signed_bits(word & 0xFFFFF, 20) * 0.01
    track["speed_ms"] = round(math.hypot(east, north), 2)
    if east or north:
        track["heading_deg"] = round(math.degrees(math.atan2(east, north)) % 360, 2)


def _climb(track, raw):
    track["vertical_rate_ms"] = round(signed_bits(int.from_bytes(raw, "big") & 0xFFFFF, 20) * 0.01, 2)


ITEMS = (
    (2, _source),                               # 010
    (2, _destination),                          # 015
    (3, _text("uas_manufacturer")),             # 020
    (3, _text("uas_model")),                    # 030
    (12, _text("uas_serial")),                  # 040
    (2, _text("uas_registration_country")),     # 050
    (3, _time),                                 # 070
    (8, _position),                             # 080
    (3, _height("alt_m")),                      # 090 above mean sea level
    (3, _height("alt_agl_m")),                  # 100 above ground
    (2, _accuracy),                             # 110
    (1, _risk),                                 # 120
    (EXPLICIT, None),                           # SP
    (5, _velocity),                             # 185
    (3, _climb),                                # 220
)


def decode_record(data: bytes, pos: int) -> tuple[dict, int]:
    track = {"target_type": "uas"}
    pos = read_record(data, pos, ITEMS, track)
    if "uas_serial" in track:           # without a serial number nothing tells two drones apart: no name, each report stands for itself
        names = (track.get(k) for k in ("uas_registration_country", "uas_manufacturer", "uas_model", "uas_serial"))
        track["uid"] = "UAS-" + "-".join(name for name in names if name)
        track["callsign"] = track["uas_serial"]
    return track, pos


def hints(track: dict) -> dict | None:
    return {"event": "track"} if "lat_deg" in track else None
