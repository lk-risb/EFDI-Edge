"""CAT-153 Special Purpose Message, MADAP plan server interface (Interface Design Description, edition 3.0, section 4.3): a message of the
users' own between workstations. The document does not describe any contents, the text message (type 1) included, so they stay hex.

The document's table for this category names its items I151/...; the item descriptions say I153. I153/050 has no length of its own: I153/040
gives it, and contents without it are refused.
"""

from __future__ import annotations

from protocols.vendors.asterix.cat151 import DESTINATION, SOURCE, hints  # noqa: F401
from protocols.vendors.asterix.items import own, read_record

LABEL = "ASTERIX CAT-153 Ed.3.0"


def _type(track, raw):
    if 1 <= raw[0] <= 7:                # 0 is not used
        track["special_contents_type"] = raw[0]


def _length(track, raw):
    track["special_contents_length"] = raw[0]


def _contents(track, data, pos):
    if "special_contents_length" not in track:
        raise ValueError("special contents without their length")
    end = pos + track["special_contents_length"]
    if end > pos:
        track["special_contents_hex"] = data[pos:end].hex()
    return end


ITEMS = (
    DESTINATION,        # 010
    SOURCE,             # 020
    (1, _type),         # 030
    (1, _length),       # 040
    (own, _contents),   # 050
)


def decode_record(data: bytes, pos: int) -> tuple[dict, int]:
    track: dict = {}
    pos = read_record(data, pos, ITEMS, track)
    return track, pos
