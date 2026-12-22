"""CAT-238 Service Prediction Reports, edition 1.1 (EUROCONTROL-SPEC-0149-27): the tiles of a surveillance service volume, and when which of
them are predicted to be unserviceable. A tile with no prediction is serviceable.

2D and 3D predictions go into one list `predictions`; a 3D entry also has `min_alt_ft` and `max_alt_ft` (above mean sea level).
"""

from __future__ import annotations

from protocols.vendors.asterix.common import s24, signed_bits, u16, u32
from protocols.vendors.asterix.items import EXPLICIT, read_record, repeated

LABEL = "ASTERIX CAT-238 Ed.1.1"
_RECORDS = {1: "service_volume_definition", 2: "service_prediction_report"}
_STATUS = {6: "unserviceable", 7: "unknown"}
_ALL_TILES = 65535


def _source(track, raw):
    track["sac"], track["sic"] = raw


def _time(track, raw):
    track["tod_s"] = int.from_bytes(raw, "big") / 128.0


def _record_type(track, raw):
    if raw[0] in _RECORDS:
        track["record_type"] = _RECORDS[raw[0]]


def _number(name):
    return lambda track, raw: track.__setitem__(name, int.from_bytes(raw, "big"))


def _volume(track, raw):
    total, size = u16(raw[1:3]), u16(raw[3:5])
    if raw[0]:
        track["iodsvd"] = raw[0]
    if 1 <= total <= 65534:
        track["total_tiles"] = total
    if size & 0x7FFF:
        if size & 0x8000:
            track["tile_size_deg"] = round((size & 0x7FFF) / 2**13, 7)
        else:
            track["tile_size_m"] = (size & 0x7FFF) * 10


def _tiles(track, raw):
    tiles = track["tiles"] = []
    for k in range(1, len(raw), 8):
        number = u16(raw[k:k + 2])
        lat, lon = (s24(raw[i:i + 3]) * 180.0 / 2**23 for i in (k + 2, k + 5))
        if 1 <= number <= 65534 and abs(lat) <= 90:
            tiles.append({"tile_id": number, "lat_deg": round(lat, 6), "lon_deg": round(lon, 6)})


def _report(track, raw):
    if raw[0]:
        track["iodsvd"] = raw[0]
    track["report_generated_unix_s"], track["start_unix_s"] = u32(raw[1:5]), u32(raw[5:9])
    if raw[9]:
        track["time_intervals"] = raw[9]
    if raw[10]:
        track["interval_length_s"] = raw[10] * 30
    track["total_predictions"] = u16(raw[11:13])


def _predictions(size):
    def read(track, raw):
        out = track.setdefault("predictions", [])
        for k in range(2, len(raw), size):
            number, (flags, offset, duration) = u16(raw[k:k + 2]), raw[k + 2:k + 5]
            entry = {}
            if number == _ALL_TILES:
                entry["all_tiles"] = True
            elif number:
                entry["tile_id"] = number
                if flags >> 3:
                    entry["tile_count"] = flags >> 3
            if flags & 7 in _STATUS:
                entry["status"] = _STATUS[flags & 7]
            entry["offset_intervals"] = offset
            if duration:
                entry["duration_intervals"] = duration
            if size == 7:
                for name, byte in zip(("min_alt_ft", "max_alt_ft"), raw[k + 5:k + 7]):
                    if signed_bits(byte, 8) >= -2:
                        entry[name] = signed_bits(byte, 8) * 1000
            out.append(entry)
    return read


def _special(track, raw):
    track["special_purpose_hex"] = raw[1:].hex()


ITEMS = (
    (2, _source),                                   # 010
    (3, _time),                                     # 077
    (1, _record_type),                              # 000
    (3, _number("message_id")),                     # 005
    (1, _number("service_id")),                     # 015
    (5, _volume),                                   # 080
    (repeated(8), _tiles),                          # 085
    (13, _report),                                  # 090
    (repeated(5, 2), _predictions(5)),              # 095
    (repeated(7, 2), _predictions(7)),              # 096
    (EXPLICIT, _special),                           # SP
)


def decode_record(data: bytes, pos: int) -> tuple[dict, int]:
    track = {}
    pos = read_record(data, pos, ITEMS, track)
    return track, pos


def hints(track: dict) -> dict | None:
    return {"event": "sensor"}
