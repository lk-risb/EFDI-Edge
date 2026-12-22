"""One spelling for the identifiers of a track, whatever its source wrote: the same aircraft must not become two markers because one feed says
`4ca7b1` and another ` 0x4CA7B1`, and two aircraft must not become one because both carry a placeholder. Pure: a record in, the record out.

What is not clearly an identifier is not guessed: it is moved aside (`icao24_raw`), so it can neither join nor hide anything."""
from __future__ import annotations

import re

_ICAO = re.compile(r"(?:icao(?:24)?|hex|mode-?s)?[\s:_=-]*(?:0x)?([0-9a-f]{1,6})h?", re.I)
_NO_ICAO = {"000000", "ffffff"}              # what a transponder or a decoder sends when it has no address: many aircraft at once
_MMSI = re.compile(r"(?:mmsi)?[\s:_=-]*(\d{1,9})(?:\.0)?", re.I)
_FLIGHT = re.compile(r"([A-Z]{2,3})0+(\d+[A-Z]{0,2})")
# What XML 1.0 cannot carry: control characters (not tab, line feed, carriage return), lone surrogates, U+FFFE and U+FFFF.
XML_FORBIDDEN = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def clean_text(track: dict) -> dict:
    """Drop from every text of `track` (in place, and returned) the characters no XML or JSON output can carry: the track keeps, they go."""
    for key, value in track.items():
        if isinstance(value, str) and XML_FORBIDDEN.search(value):
            track[key] = XML_FORBIDDEN.sub("", value)
    return track


def icao(value) -> str:
    """The 24-bit address as six lower-case hex digits, or ''. A `~` marks an address that is not an ICAO one (TIS-B, readsb). A JSON number is
    refused: 480123 may be the hex digits or their decimal value, and the wrong one is another aircraft."""
    if not isinstance(value, str):
        return ""
    match = _ICAO.fullmatch(value.strip(" \t\r\n\0"))
    address = match.group(1).lower().zfill(6) if match else ""
    return "" if address in _NO_ICAO else address


def mmsi(value) -> str:
    """The MMSI as nine digits (a feed that sends a number loses the leading zeros of a coast station), or ''."""
    if isinstance(value, bool) or value is None:
        return ""
    match = _MMSI.fullmatch(str(value).strip(" \t\r\n\0"))
    return match.group(1).zfill(9) if match and int(match.group(1)) else ""


def squawk(value) -> str:
    """The Mode 3/A code as four octal digits, or ''."""
    if isinstance(value, bool) or value is None:
        return ""
    text = str(value).strip(" \t\r\n\0")
    return text.zfill(4) if re.fullmatch(r"[0-7]{1,4}", text) else ""


def name_key(value) -> str:
    """A call sign or registration for comparing only: LOT 123, lot-123, LOT0123 and `LOT123__` are one name. The IATA form (LO123) is not
    known to be LOT123 and stays another name."""
    text = re.sub(r"[\s\0_@-]+", "", str(value or "")).upper()
    match = _FLIGHT.fullmatch(text)
    return match.group(1) + match.group(2) if match else text


def normalize(track: dict) -> dict:
    """Rewrite the identifiers of `track` in place (and return it). Call signs keep their spelling, only filler at the ends goes."""
    clean_text(track)
    raw = track.get("icao24")
    if raw not in (None, ""):
        address = icao(raw)
        if address:
            track["icao24"] = address
        else:
            del track["icao24"]
            track["icao24_raw"] = str(raw)[:32]
            text = re.sub(r"[^A-Za-z0-9]", "", str(raw)).lower()
            if text and text not in _NO_ICAO and not track.get("uid"):
                track["uid"] = "nonicao-" + text[:32]        # still one object from report to report
    for key, clean in (("mmsi", mmsi), ("squawk", squawk)):
        if track.get(key) not in (None, ""):
            value = clean(track[key])
            if value:
                track[key] = value
            else:
                del track[key]
    for key in ("callsign", "registration"):
        if isinstance(track.get(key), str):
            track[key] = track[key].strip(" \t\r\n\0@")
            if track.get("icao24") or track.get("squawk"):      # the filler of an aircraft's eight characters; a TAK user may end in one
                track[key] = track[key].rstrip("_ ")
    return track
