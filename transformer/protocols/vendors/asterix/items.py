"""Reads one ASTERIX record by a table of its items, for the categories that have a file of their own (cat<N>.py).

A category lists its items in FRN order, each as (length, handler), or None for a spare FRN. Lengths: a number of octets, `extended(n)`,
`repeated(n)`, EXPLICIT, or `own`. A handler gets (track, the item's octets); None skips the item. The handler of an `own` item gets
(track, data, position) and returns the position after it: for compound items.

A record that cannot be read to its end raises ValueError: where one item ends wrongly, everything after it would be read wrongly.
"""

from __future__ import annotations

from protocols.vendors.asterix.common import parse_fspec


def extended(first: int):
    """`first` octets; the last bit (FX) of the last one says that another octet follows."""
    def end(data: bytes, pos: int) -> int:
        pos += first
        while data[pos - 1] & 1:
            pos += 1
            if pos > len(data):
                raise ValueError("extended item without an end")
        return pos
    return end


def repeated(size: int, head: int = 1):
    """A count (`head` octets), then that many times `size` octets."""
    return lambda data, pos: pos + head + size * int.from_bytes(data[pos:pos + head], "big")


def EXPLICIT(data: bytes, pos: int) -> int:
    """The first octet is the length and counts itself (special purpose and reserved expansion fields)."""
    if not data[pos]:
        raise ValueError("item of length 0")
    return pos + data[pos]


own = object()


def read_record(data: bytes, pos: int, items: tuple, track: dict) -> int:
    """Fill `track` from the record at `pos`; the position after it."""
    present, pos = parse_fspec(data, pos)
    if not present or data[pos - 1] & 1:
        raise ValueError("FSPEC without an end")
    for frn, is_there in enumerate(present, 1):
        if not is_there:
            continue
        item = items[frn - 1] if frn <= len(items) else None
        if item is None:
            raise ValueError("item {} is not in this edition".format(frn))
        length, handler = item
        try:
            if length is own:
                end = handler(track, data, pos)
            else:
                end = pos + length if isinstance(length, int) else length(data, pos)
        except IndexError:
            raise ValueError("item {} is cut".format(frn)) from None
        if not pos <= end <= len(data):
            raise ValueError("item {} is cut".format(frn))
        if length is not own and handler is not None:
            handler(track, data[pos:end])
        pos = end
    return pos
