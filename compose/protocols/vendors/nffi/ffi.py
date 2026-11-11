#!/usr/bin/env python3
"""Raw APP-11(D) FFI XML on Zenoh -> normalized friendly-force tracks.

The FFI counterpart of nffi.py: NFFI (STANAG 5527) and FFI (the APP-11 Edition D FriendlyForceInformation message) carry the same kind of
track, a position with an identity and a symbol, in two message formats, and SitaWare's NFFI and FFI Manager writes either. This decoder
takes the FFI one and publishes the same normalized tracks nffi.py does, on the same topics, so everything after it (fusion, tak_layer,
sitaware_layer) treats a track alike whichever format it came in.

Raw input:  <PREFIX>/<ORG>/raw/ffi/<source-id>
Output:     <PREFIX>/<ORG>/{domain}/nato/c2/friendly/unit/json/tracks   (domain by the symbol, land when it says nothing)

The structure is the one a live SitaWare Headquarters 6.21 IP1 server writes as FFI (docs/references/nffi/NFFI.md): root
mtf:FriendlyForceInformation in urn:nato:mtf:app-11(d):1:ffi, then one or more TrackInformation, each with TrackSource (TransponderId,
System, Subsystem), TrackPositionalData (Time, and Location as degrees and minutes) and TrackIdentificationData (UnitSymbol,
SymbolStandard, UnitShortName). Elements are matched by local name. Not seen in any capture, so not decoded: speed, course, altitude.

UnitSymbol is the 15-character letter code under APP-6(B), or the 20-digit APP-6(D) code under APP-6(D); the domain of a numeric symbol is
its symbol set (digits 5-6: 01 air, 02 air missile, 05 space, 10-27 land, 30-36 sea; set names checked against the APP-6D symbol-set
tables of the milstd package). A track this pod itself sent to SitaWare (this pod's system and subsystem TAK, or a transponderId this pod
published) and SitaWare sends back is dropped (fusion.is_own_force_track); a partner pod's tracks are kept.
"""

import re
import time
from datetime import datetime, timezone
from xml.sax.saxutils import escape as xml_escape

import defusedxml.ElementTree as ET
from protocols.vendors.nffi import nffi

# APP-6(D) symbol set (digits 5-6 of the 20-digit code) -> output domain
_DOMAIN_BY_SYMBOL_SET = {
    "01": "air", "02": "air", "05": "space", "06": "space",
    "10": "land", "11": "land", "15": "land", "20": "land", "25": "land", "27": "land", "40": "land",
    "30": "sea", "35": "sea", "36": "sea",
}


def domain_of(unit_symbol) -> str:
    """The domain of a UnitSymbol: by symbol set for a numeric APP-6(D) code, else as nffi.py does for a letter code."""
    symbol = str(unit_symbol or "").strip()
    if len(symbol) >= 20 and symbol.isdigit():
        return _DOMAIN_BY_SYMBOL_SET.get(symbol[4:6], "land")
    return nffi.domain_of(symbol)


def _text(elem, name):
    child = nffi._child(elem, name) if elem is not None else None
    if child is not None and child.text and child.text.strip():
        return child.text.strip()
    return None


def _time_epoch(elem) -> float | None:
    try:
        parts = [int(_text(elem, tag)) for tag in ("Year4Digit", "MonthNumeric", "Day", "HourTime", "MinuteTime", "SecondTime")]
        return datetime(*parts, tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def _coordinate(location, prefix: str, negative: str) -> float | None:
    """Degrees and decimal minutes with a hemisphere letter (LatitudeDegrees, LatitudeMinutes04DecimalPlaces, LatitudinalHemisphere)."""
    hemisphere = {"Latitude": "LatitudinalHemisphere", "Longitude": "LongitudinalHemisphere"}[prefix]
    try:
        degrees = float(_text(location, prefix + "Degrees"))
        minutes = float(_text(location, prefix + "Minutes04DecimalPlaces"))
    except (TypeError, ValueError):
        return None
    value = degrees + minutes / 60.0
    return -value if (_text(location, hemisphere) or "").upper() == negative else value


def _parse_track(info) -> dict | None:
    positional = nffi._child(info, "TrackPositionalData")
    location = nffi._child(positional, "Location") if positional is not None else None
    if location is None:
        return None
    lat, lon = _coordinate(location, "Latitude", "S"), _coordinate(location, "Longitude", "W")
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None

    source = nffi._child(info, "TrackSource")
    system, subsystem, transponder = _text(source, "System"), _text(source, "Subsystem"), _text(source, "TransponderId")
    ident = nffi._child(info, "TrackIdentificationData")
    symbol, standard, short_name = _text(ident, "UnitSymbol"), _text(ident, "SymbolStandard"), _text(ident, "UnitShortName")

    stable_id = "-".join(part for part in (system, subsystem, transponder) if part) or short_name or "unknown"
    track = {
        "_ts": time.time(),
        "_src": "ffi",
        "uid": "FFI-" + stable_id,
        "sensor_id": stable_id,
        "callsign": short_name or stable_id,
        "lat_deg": round(lat, 6),
        "lon_deg": round(lon, 6),
        "affiliation": "friendly",           # a Friendly Force Information exchange is friendly-force-only by definition
        "nffi_affiliation": "FRIEND",
        "source_system": system,
        "source_subsystem": subsystem,
        "transponder_id": transponder,
    }
    epoch = _time_epoch(nffi._child(positional, "Time"))
    if epoch is not None:
        track["ffi_time_epoch_s"] = epoch
    if symbol:
        track["unit_type"] = symbol
        if standard:
            track["symbol_standard"] = standard
        echelon = nffi._echelon(symbol) if not symbol.isdigit() else None
        if echelon:
            track["nffi_echelon"] = echelon
    label = nffi._child(info, "TrackSecurityLabel")
    classification = _text(nffi._child(label, "TrackSecurityClassification") if label is not None else None, "SecurityClassificationExtended")
    if classification:
        track["classification"] = classification
    return track


def parse_ffi(xml_bytes: bytes) -> list[dict]:
    """Parse an APP-11(D) FriendlyForceInformation document; return one track dict per TrackInformation."""
    try:
        root = ET.fromstring(xml_bytes)
    except (ET.ParseError, ValueError) as exc:
        print("FFI XML parse error:", exc, flush=True)
        return []
    tracks = []
    for info in (e for e in root if nffi._local(e.tag) == "TrackInformation"):
        parsed = _parse_track(info)
        if parsed is not None:
            tracks.append(parsed)
    return tracks


def _ffi_time_xml(epoch: float) -> str:
    t = datetime.fromtimestamp(float(epoch), tz=timezone.utc)
    return ("<Year4Digit>{:04d}</Year4Digit><MonthNumeric>{:02d}</MonthNumeric><Day>{:02d}</Day><TimeDelimiter>T</TimeDelimiter>"
            "<HourTime>{:02d}</HourTime><MinuteTime>{:02d}</MinuteTime><SecondTime>{:02d}</SecondTime><TimeZoneZulu>Z</TimeZoneZulu>"
            ).format(t.year, t.month, t.day, t.hour, t.minute, t.second)


def _ffi_location_xml(lat: float, lon: float) -> str:
    def part(value: float, width: int):
        degrees, minutes = divmod(round(abs(value) * 60.0, 4), 60.0)
        return "{:0{}d}".format(int(degrees), width), "{:07.4f}".format(minutes)
    lat_d, lat_m = part(lat, 2)
    lon_d, lon_m = part(lon, 3)
    return ("<Location><LatitudeDegrees>{}</LatitudeDegrees><LatitudeMinutes04DecimalPlaces>{}</LatitudeMinutes04DecimalPlaces>"
            "<LatitudinalHemisphere>{}</LatitudinalHemisphere><Hyphen>-</Hyphen><LongitudeDegrees>{}</LongitudeDegrees>"
            "<LongitudeMinutes04DecimalPlaces>{}</LongitudeMinutes04DecimalPlaces><LongitudinalHemisphere>{}</LongitudinalHemisphere></Location>"
            ).format(lat_d, lat_m, "N" if lat >= 0 else "S", lon_d, lon_m, "E" if lon >= 0 else "W")


def build_ffi(tracks: list[dict], originator: str = "", published: float | None = None) -> bytes | None:
    """One APP-11(D) FriendlyForceInformation document with one TrackInformation per track dict, the reverse of `parse_ffi` and in the structure a SitaWare 6.21
    IP1 server writes. Keys: lat_deg, lon_deg, source_system, source_subsystem, transponder_id, callsign, unit_type, symbol_standard, ffi_time_epoch_s or _ts,
    classification. A track with no usable position is left out; None when none is left. No IP1 framing and no TAK-only filtering (that is the SitaWare layer's)."""
    esc = lambda text: xml_escape(str(text))                                      # noqa: E731
    body = ""
    for track in tracks:
        try:
            lat, lon = float(track["lat_deg"]), float(track["lon_deg"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        label = esc(track.get("classification") or "UNCLASSIFIED")
        epoch = track.get("ffi_time_epoch_s") or track.get("_ts") or time.time()
        short = track.get("callsign")
        body += ("<TrackInformation><TrackSource><TransponderId>{uid}</TransponderId><System>{system}</System><Subsystem>{subsystem}</Subsystem></TrackSource>"
                 "<TrackSecurityLabel><TrackSecurityPolicy>0</TrackSecurityPolicy><TrackSecurityClassification><SecurityClassificationExtended>{label}"
                 "</SecurityClassificationExtended></TrackSecurityClassification><TrackSecurityCategory>0</TrackSecurityCategory></TrackSecurityLabel>"
                 "<TrackPositionalData><Time>{time}</Time>{location}</TrackPositionalData>"
                 "<TrackIdentificationData>{symbol}{standard}{short}</TrackIdentificationData></TrackInformation>"
                 ).format(uid=esc(track.get("transponder_id") or track.get("sensor_id") or short or "unknown"), system=esc(track.get("source_system") or "EFDI"),
                          subsystem=esc(track.get("source_subsystem") or "-"), label=label, time=_ffi_time_xml(epoch), location=_ffi_location_xml(lat, lon),
                          symbol="<UnitSymbol>{}</UnitSymbol>".format(esc(track["unit_type"])) if track.get("unit_type") else "",
                          standard="<SymbolStandard>{}</SymbolStandard>".format(esc(track["symbol_standard"])) if track.get("symbol_standard") else "",
                          short="<UnitShortName>{}</UnitShortName>".format(esc(short)) if short else "")
    if not body:
        return None
    head = ('<mtf:FriendlyForceInformation xmlns:mtf="urn:nato:mtf:app-11(d):1:ffi" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" mtfid="FFI">'
            "<MessageIdentifier><MessageTextFormatIdentifier>FFI</MessageTextFormatIdentifier><Standard>APP-11(D)</Standard><Version>1</Version>"
            "<Originator>{}</Originator><ReferenceTimeOfPublication><DateTimeIso>{}</DateTimeIso></ReferenceTimeOfPublication>"
            "<MessageSecurityPolicy>0</MessageSecurityPolicy></MessageIdentifier><GeodeticDatum><GeodeticDatum>WGE</GeodeticDatum></GeodeticDatum>"
            ).format(esc(originator), _ffi_time_xml(published if published is not None else time.time()))
    return (head + body + "</mtf:FriendlyForceInformation>").encode("utf-8")


def decode(data: bytes, origin: str = "") -> list[tuple[dict, dict]]:
    """An APP-11(D) FFI document -> [(track, hints)]. No keys, no session: the route file beside this protocol decides where the result goes."""
    return nffi.decode(data, origin, parse=parse_ffi, domain=domain_of)


encode = build_ffi         # the encoder of this protocol sits in the same file


def sniff(data: bytes, key: str = "", route: dict | None = None) -> bytes | None:
    """The bytes as this protocol's route reads them when `data` is an APP-11 FFI document (root FriendlyForceInformation), else None."""
    match = nffi._ROOT_ELEMENT.match(data[:2048])
    return data if match and match.group(1) == b"FriendlyForceInformation" else None
