"""CAT-239 FOD Detection Alert Reports, edition 1.0 (EUROCONTROL-SPEC-0149-26): foreign object debris on a runway.

Where the document contradicts itself, the item descriptions are taken over the UAP table:
- The UAP gives I239/150 the length "1+" and I239/160 "3"; the descriptions give 3 octets and a count with that many codes.
- I239/030 is called one octet, but its drawing and the UAP have two.
- Table 2 lists an I239/020 "record length" that is in no UAP place.
The codes of I239/160 are defined by the sending system and stay numbers.
"""

from __future__ import annotations

from protocols.vendors.asterix.common import s24, u16
from protocols.vendors.asterix.items import EXPLICIT, extended, read_record, repeated

LABEL = "ASTERIX CAT-239 Ed.1.0"
_TYPES = {1: "fod_alert", 2: "fod_alert_termination"}


def _source(track, raw):
    track["sac"], track["sic"] = raw


def _message(track, raw):
    if raw[0] in _TYPES:
        track["message_type"] = _TYPES[raw[0]]
        if raw[0] == 2:
            track["_delete"] = True


def _alert(track, raw):
    track["alert_id"] = u16(raw)


def _time(name):
    return lambda track, raw: track.__setitem__(name, int.from_bytes(raw, "big") / 128.0)


def _position(track, raw):
    lat, lon = (s24(raw[k:k + 3]) * 180.0 / 2**23 for k in (0, 3))
    if abs(lat) <= 90:
        track["lat_deg"], track["lon_deg"] = round(lat, 6), round(lon, 6)


def _size(track, raw):
    track["target_length_m"], track["target_width_m"] = raw[0] / 100.0, raw[1] / 100.0


def _codes(track, raw):
    codes = [code for code in raw[1:] if code]
    if codes:
        track["fod_codes"] = codes


def _identity(track, raw):
    text = "".join(chr(octet >> 1) for octet in raw).strip("\x00 ")
    if text:
        track["potential_source"] = text if text.isprintable() else raw.hex()


def _special(track, raw):
    track["special_purpose_hex"] = raw[1:].hex()


ITEMS = (
    (2, _source),                               # 010
    (1, _message),                              # 000
    (2, _alert),                                # 030
    (3, _time("tod_s")),                        # 070
    (6, _position),                             # 130
    (2, _size),                                 # 140
    (3, _time("first_detected_tod_s")),         # 150
    (repeated(1), _codes),                      # 160
    (extended(1), _identity),                   # 170
    (3, _time("terminated_tod_s")),             # 200
    (EXPLICIT, _special),                       # SP
)


def decode_record(data: bytes, pos: int) -> tuple[dict, int]:
    track = {}
    pos = read_record(data, pos, ITEMS, track)
    if "sac" in track and "alert_id" in track:
        track["uid"] = "FOD-{:03}-{:03}-{}".format(track["sac"], track["sic"], track["alert_id"])
    return track, pos


def hints(track: dict) -> dict | None:
    return {"event": "alert"}
