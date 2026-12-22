"""CAT-151 Association Message, MADAP plan server interface (Interface Design Description, edition 3.0, section 4.1): a controller's request to
tie a Mode 3/A code to a call sign, and the answer. The destination and source items are also those of CAT-152 and CAT-153.
"""

from __future__ import annotations

from protocols.vendors.asterix.common import u16
from protocols.vendors.asterix.items import read_record, repeated

LABEL = "ASTERIX CAT-151 Ed.3.0"
_MESSAGE = {1: "association_request", 2: "deassociation_request", 3: "acknowledgement", 4: "negative_acknowledgement"}


def _destination(track, raw):
    track["dest_centre"], track["dest_workstation"] = raw


def _source(track, raw):
    track["source_centre"], track["source_workstation"] = raw
    track["sac"], track["sic"] = raw


DESTINATION, SOURCE = (2, _destination), (2, _source)


def _message(track, raw):
    if raw[0] in _MESSAGE:
        track["msg_type"] = _MESSAGE[raw[0]]


def _association(track, raw):
    track["association_id"] = u16(raw)


def _plain(raw):
    return raw.decode("ascii", "replace").strip("\x00 ")


def _callsign(track, raw):
    text = _plain(raw)
    if text and text.isascii() and text.isprintable():
        track["callsign"] = text


def _error(track, raw):
    text = _plain(raw[1:])
    if text:
        track["error_text"] = text if text.isascii() and text.isprintable() else raw[1:].hex()


def _squawk(track, raw):
    if all(0x30 <= octet <= 0x37 for octet in raw):     # "zzzz": no code
        track["squawk"] = raw.decode("ascii")


ITEMS = (
    DESTINATION,                                # 010
    SOURCE,                                     # 020
    (1, _message),                              # 030
    (2, _association),                          # 040
    (4, _squawk),                               # 050
    (7, _callsign),                             # 060
    (repeated(1), _error),                      # 070, the length octet does not count itself
)


def decode_record(data: bytes, pos: int) -> tuple[dict, int]:
    track: dict = {}
    pos = read_record(data, pos, ITEMS, track)
    return track, pos


def hints(track: dict) -> dict | None:
    return {"event": "message"}
