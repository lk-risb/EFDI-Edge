"""The page format of an edge router's cut-link spool (`edge_spool.py` in EFDI-Edge writes it, the gateway's backfill puller reads it).

Pure bytes in, bytes out: no Zenoh, no files. A page is the reply to one query for a feed's stored frames:

    "SPL1" | u32 count | count x ( u64 sequence | f64 time | u32 length | payload )     (big-endian)

`sequence` is the spool's own increasing number for that feed (the puller asks for what comes after the last one it stored);
`time` is when the edge received the frame (seconds, UTC); `payload` is exactly the bytes the edge would have published live.
"""

from __future__ import annotations

import struct

MAGIC = b"SPL1"
_HEAD = struct.Struct(">4sI")
_ROW = struct.Struct(">QdI")
MAX_PAGE_FRAMES = 5000
MAX_FRAME_BYTES = 1 << 20


def pack_page(rows) -> bytes:
    rows = list(rows)
    out = [_HEAD.pack(MAGIC, len(rows))]
    for sequence, when, payload in rows:
        out.append(_ROW.pack(int(sequence), float(when), len(payload)))
        out.append(bytes(payload))
    return b"".join(out)


def unpack_page(data: bytes) -> list[tuple[int, float, bytes]]:
    """The frames of a page, or ValueError when it is not a well-formed page (a truncated or foreign reply is never half-read)."""
    if len(data) < _HEAD.size:
        raise ValueError("page too short")
    magic, count = _HEAD.unpack_from(data, 0)
    if magic != MAGIC:
        raise ValueError("not a spool page")
    if count > MAX_PAGE_FRAMES:
        raise ValueError("page claims {} frames".format(count))
    rows, offset = [], _HEAD.size
    for _ in range(count):
        if offset + _ROW.size > len(data):
            raise ValueError("page cut short")
        sequence, when, length = _ROW.unpack_from(data, offset)
        offset += _ROW.size
        if length > MAX_FRAME_BYTES or offset + length > len(data):
            raise ValueError("frame cut short")
        rows.append((sequence, when, data[offset:offset + length]))
        offset += length
    if offset != len(data):
        raise ValueError("bytes after the last frame")
    return rows
