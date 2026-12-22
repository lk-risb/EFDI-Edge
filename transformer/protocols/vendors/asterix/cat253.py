"""CAT-253 Remote Station Monitoring and Control, edition 12.0. The category can carry control commands for a station: this only reads them,
nothing acts on them. Application data stays hex: its meaning is agreed between the two ends.

The document has four UAPs (sections 2.2 to 2.5) and no octet says which one a record uses, so only the proposed standard UAP of section 2.2
is read. A record that does not fit it is refused: a compulsory item (010, 015, 025, 030, 040) is missing, there is no destination, the
message type is none of the 21, application data come without their structure, or the source application is 2 (the ERCAMS application, whose
UAP is that of section 2.3). A record of section 2.3 to 2.5 could still fit by chance.

Where the document contradicts itself: I253/080 is said to be extended by one octet, but its note 5 and FX bit speak of whole status segments,
so each extension is read as four octets (start index, count, status). START INDEX is 16 bits ("bits-32/31" is a slip). The message table has
a "Transparent Data Message" that no message type number stands for.
"""

from __future__ import annotations

from protocols.vendors.asterix.common import u16
from protocols.vendors.asterix.items import EXPLICIT, read_record, repeated

LABEL = "ASTERIX CAT-253 Ed.12.0"
_MESSAGE = dict(enumerate((
    "time_and_day", "connect_request", "connect_response", "connect_release", "command_token_request", "command_token_release",
    "command_token_assign", "command_message", "complete_status_transfer", "delta_status_transfer", "complete_status_transfer_request",
    "centre_exchange", "centre_status", "centre_transparent", "centre_resynchronisation_request", "radar_monitoring_start",
    "radar_monitoring_stop", "acknowledgement", "error", "alarm", "alive"), 1))
_ERCAMS = 2


def _source(track, raw):
    track["sac"], track["sic"] = raw


def _number(name, value=lambda raw: int.from_bytes(raw, "big")):
    return lambda track, raw: track.__setitem__(name, value(raw))


def _destinations(track, raw):
    if not raw[0]:
        raise ValueError("no destination")
    track["destinations"] = [{"sac": raw[k], "sic": raw[k + 1], "local_id": raw[k + 2]} for k in range(1, len(raw), 3)]


def _message(track, raw):
    if raw[0] & 63 not in _MESSAGE:
        raise ValueError("unknown message type: not the standard UAP")
    track["msg_type"] = _MESSAGE[raw[0] & 63]
    track["high_priority"], track["ack_required"] = bool(raw[0] & 0x80), bool(raw[0] & 0x40)


def _sequence(track, raw):
    if raw[0]:
        track["msg_sequence_ids"] = [u16(raw[k:k + 2]) for k in range(1, len(raw), 2)]


def _origin(track, raw):
    track["origin_sac"], track["origin_sic"], track["origin_local_id"] = raw


def _blocking(track, raw):
    track["total_blocks"], track["block_number"] = raw


def _segments(data, pos):
    pos += 4
    while data[pos - 1] & 1:
        pos += 4
    return pos


def _structure(track, raw):
    track["app_data_structure"] = [
        {"start_index": u16(raw[k:k + 2]), "count": raw[k + 2], "stale": bool(raw[k + 3] & 0x80), "simulated": bool(raw[k + 3] & 0x40),
         "local_control": bool(raw[k + 3] & 0x20), "data_included": bool(raw[k + 3] & 0x10), "application_bits": raw[k + 3] >> 1 & 7}
        for k in range(0, len(raw), 4)]


ITEMS = (
    (2, _source),                                               # 010
    (1, _number("source_local_id")),                            # 015
    (repeated(3), _destinations),                               # 025
    (2, _number("source_application_id")),                      # 030
    (1, _message),                                              # 040
    (repeated(2), _sequence),                                   # 050
    (3, _number("tod_s", lambda raw: int.from_bytes(raw, "big") / 128)),        # 070
    (3, _origin),                                               # 035
    (2, _blocking),                                             # 060
    (_segments, _structure),                                    # 080
    (repeated(16), _number("app_data_hex", lambda raw: raw[1:].hex())),         # 090
    (EXPLICIT, _number("transparent_data_hex", lambda raw: raw[1:].hex())),     # 100
    (EXPLICIT, _number("sp_hex", lambda raw: raw[1:].hex())),   # SP
    (EXPLICIT, _number("re_hex", lambda raw: raw[1:].hex())),   # RE
)


def decode_record(data: bytes, pos: int) -> tuple[dict, int]:
    track: dict = {}
    pos = read_record(data, pos, ITEMS, track)
    if not {"sac", "source_local_id", "destinations", "source_application_id", "msg_type"} <= set(track):
        raise ValueError("a compulsory item is missing: not the standard UAP")
    if track["source_application_id"] == _ERCAMS:
        raise ValueError("ERCAMS uses another UAP")
    if "app_data_hex" in track and "app_data_structure" not in track:
        raise ValueError("application data without their structure")
    return track, pos


def hints(track: dict) -> dict | None:
    return {"event": "message"}
