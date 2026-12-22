"""CAT-152 Time Stamp Message, MADAP plan server interface (Interface Design Description, edition 3.0, section 4.2): an alive message."""

from __future__ import annotations

from protocols.vendors.asterix.cat151 import DESTINATION, SOURCE, hints  # noqa: F401
from protocols.vendors.asterix.items import read_record

LABEL = "ASTERIX CAT-152 Ed.3.0"


def _time(track, raw):
    track["tod_s"] = int.from_bytes(raw, "big") / 128.0


ITEMS = (
    DESTINATION,        # 010
    SOURCE,             # 020
    (3, _time),         # 030
)


def decode_record(data: bytes, pos: int) -> tuple[dict, int]:
    track: dict = {}
    pos = read_record(data, pos, ITEMS, track)
    return track, pos
