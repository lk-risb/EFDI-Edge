#!/usr/bin/env python3
"""Raw NATO NFFI XML on Zenoh -> normalized friendly-force tracks.

Subscribes to complete NFFI XML documents already published by a partner system
through its attached Zenoh router. This module owns no source socket, endpoint,
or vendor-specific connection logic.

NFFI is the Friendly Force Tracking exchange used by ADatP-36 / STANAG 5527.
STANAG 4677 is a separate dismounted-soldier interoperability family; one of
its profiles can use an NFFI transport, but this generic NFFI translator does
not claim to decode the STANAG 4677 JDSSDM profile.

Targets the real STANAG 5527 NFFI schema (namespace urn:nato:fft:protocols:nffi14 or nffi13, root NFFIMessage/track*): SitaWare 6.21
writes 1.3, the element names are the same in both, so elements are matched by local name — see docs/references/nffi/NFFI.md for the
source and how it was confirmed. A track that this pod itself sent to SitaWare (this pod's system and subsystem TAK, or a transponderId this pod
published) and SitaWare sends back is dropped (fusion.is_own_force_track); a partner pod's tracks are kept.

Raw input:  <PREFIX>/<ORG>/raw/nffi/<source-id>
Output:     <PREFIX>/<ORG>/{domain}/nato/c2/friendly/unit/json/tracks
            {domain} is one of space/air/land/sea, picked per track from the
            decoded unitSymbol SIDC's Battle Dimension (land when absent).
"""

import re
import time
import xml.etree.ElementTree as ElementTree        # the builder writes with the standard library; parsing below uses defusedxml
from datetime import datetime, timezone

import defusedxml.ElementTree as ET

MAX_NFFI_XML = 10_000_000

# APP-6(A)/2525B SIDC position 3 (0-based index 2) is the Battle Dimension.
# NFFI itself is domain-agnostic — identificationData/unitSymbol is documented
# as a general APP-6(A) SIDC, not a land-only code — so the output topic's
# domain segment is derived from that character instead of being assumed.
# See docs/references/nffi/NFFI.md for the SIDC structure sourcing.
_SIDC_BATTLE_DIMENSION_INDEX = 2
_DOMAIN_BY_BATTLE_DIMENSION = {
    "P": "space",
    "A": "air",
    "G": "land",
    "S": "sea",
    "U": "sea",   # subsurface: no distinct topic domain, sea covers it
    "F": "land",  # special operations forces: ground-based by convention
}
_DEFAULT_DOMAIN = "land"  # unitSymbol absent or an unrecognized/unknown ('X') dimension

def domain_of(unit_symbol) -> str:
    """The domain (space, air, land, sea) a unitSymbol states; the translator route turns it into the output key."""
    domain = _DEFAULT_DOMAIN
    if unit_symbol and len(unit_symbol) > _SIDC_BATTLE_DIMENSION_INDEX:
        domain = _DOMAIN_BY_BATTLE_DIMENSION.get(
            unit_symbol[_SIDC_BATTLE_DIMENSION_INDEX].upper(), _DEFAULT_DOMAIN
        )
    return domain


# Symbol Modifier: Echelon/Size, SIDC positions 11-12 (0-based index 10:12).
# Source: MIL-STD-2525B Appendix B SIDC field breakdown, as implemented by
# Carmenta Engine (a GIS vendor whose product decodes this exact standard) —
# https://docs.carmenta.com/pages/milstd2525b_sidc_appendix_b.html. Not
# independently cross-checked against the DoD's own MIL-STD-2525B/APP-6A PDF
# text (too large to search directly; no second corroborating source found),
# so carries the same single-vendor-source caution as the daveb1034/NVGTools
# note in docs/references/sitaware/SITAWARE.md. The two placeholder forms
# ("--" = not displayed, "**" seen in wildcard/unspecified SIDCs) and any
# other unrecognized code are left undecoded.
_SIDC_ECHELON_INDEX = slice(10, 12)
_ECHELON_BY_SIDC_CODE = {
    "-A": "Team/Crew",
    "-B": "Squad",
    "-C": "Section",
    "-D": "Platoon/Detachment",
    "-E": "Company/Battery/Troop",
    "-F": "Battalion/Squadron",
    "-G": "Regiment/Group",
    "-H": "Brigade",
    "-I": "Division",
    "-J": "Corps/MEF",
    "-K": "Army",
    "-L": "Army Group/Front",
    "-M": "Region",
}


def _echelon(unit_symbol) -> str | None:
    if not unit_symbol:
        return None
    return _ECHELON_BY_SIDC_CODE.get(unit_symbol[_SIDC_ECHELON_INDEX])

# The real STANAG 5527 / NFFI 1.4 namespace, per the primary NC3A-authored
# XSD (fetched and read in full 2026-09-06 from a public NATO-DDS-vendor
# mirror — see docs/references/nffi/NFFI.md). Earlier versions of this file
# used a "urn:nato:nffi:2.0"-family namespace and PascalCase tag names
# (UnitInfo/Latitude/Heading/...) that do not exist in any confirmed NFFI
# edition (1.3 or 1.4, the only two with any public evidence at all) — those
# were never checked against a real schema and would not have matched real
# NFFI traffic. This parser now targets the real 1.4 element structure,
# with a namespace-less fallback for transports that strip it.


# ---------------------------------------------------------------------------
# NFFI XML parser
# ---------------------------------------------------------------------------

def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _child(elem, tag):
    """Find a direct child by local tag name, whatever the NFFI namespace (1.3 or 1.4) or none."""
    for e in elem:
        if _local(e.tag) == tag:
            return e
    return None


def _child_text(elem, tag) -> str | None:
    e = _child(elem, tag)
    if e is not None and e.text and e.text.strip():
        return e.text.strip()
    return None


def _first_attr(elems, name: str) -> str | None:
    """First non-empty value of `name` across `elems`, in order."""
    for elem in elems:
        if elem is None:
            continue
        value = elem.get(name)
        if value:
            return value
    return None


def _parse_track(track_elem) -> dict | None:
    """Decode one NFFI 1.4 <track> element (trackType) into a track dict.

    Structure per the schema: positionalData (mandatory: trackSource,
    dateTime, coordinates, optional bearing/speed/reliability/inclination),
    identificationData (optional: unitSymbol, unitShortName), operStatusData
    (optional: footprint/strength/statusCode/alert/remarks). detailData is a
    security-only extension point in this edition and carries no payload.

    Every section also independently carries secPolicyName/secClassification/
    secCategory attributes — NFFI's own flattening of the same confidentiality
    -label vocabulary (PolicyIdentifier/Classification/Category) STANAG 4778's
    Metadata Binding schema defines for NATO Core Metadata generally. Checked
    positionalData (always present) first, then identificationData, then
    operStatusData, per attribute independently.
    """
    positional = _child(track_elem, "positionalData")
    if positional is None:
        return None

    coordinates = _child(positional, "coordinates")
    if coordinates is None:
        return None
    lat = _child_text(coordinates, "latitude")
    lon = _child_text(coordinates, "longitude")
    if lat is None or lon is None:
        return None
    try:
        lat_f, lon_f = float(lat), float(lon)
    except ValueError:
        return None

    # trackSource (sourceSystem.system/.subsystem + transponderId) is the
    # schema's own "unambiguous identification of data source" — the stable
    # per-device identity. dateTime is deliberately NOT folded into uid: the
    # schema pairs it with trackSource only to dedupe identical retransmitted
    # records, and every uid using it would create a new "track" per update.
    system = subsystem = transponder_id = None
    track_source = _child(positional, "trackSource")
    if track_source is not None:
        source_system = _child(track_source, "sourceSystem")
        if source_system is not None:
            system = _child_text(source_system, "system")
            subsystem = _child_text(source_system, "subsystem")
        transponder_id = _child_text(track_source, "transponderId")

    identification = _child(track_elem, "identificationData")
    unit_symbol = unit_short_name = None
    if identification is not None:
        unit_symbol = _child_text(identification, "unitSymbol")
        unit_short_name = _child_text(identification, "unitShortName")

    # Without a transponder id the system is the same for all its units: the unit's name tells them apart
    uid_parts = [p for p in (system, subsystem, transponder_id or unit_short_name) if p]
    stable_id = "-".join(uid_parts) if uid_parts else (unit_short_name or "unknown")

    track = {
        "_ts":  time.time(),
        "_src": "nffi",
        "uid":  "NFFI-" + stable_id,
        "sensor_id": stable_id,
        "callsign": unit_short_name or stable_id,
        "lat_deg": round(lat_f, 6),
        "lon_deg": round(lon_f, 6),
        # NFFI 1.4 carries no affiliation field at all — a Friendly Force
        # Tracking exchange is friendly-force-only by definition, the same
        # reasoning stanag.py applies to PPLI (see stanag.py's own comment).
        "affiliation": "friendly",
        "nffi_affiliation": "FRIEND",
        "source_system": system,
        "source_subsystem": subsystem,
        "transponder_id": transponder_id,
    }

    altitude = _child_text(coordinates, "altitude")
    if altitude is not None:
        try:
            track["geo_alt_m"] = round(float(altitude), 1)  # schema unit: metres MSL
        except ValueError:
            pass

    bearing = _child_text(positional, "bearing")
    if bearing is not None:
        try:
            track["heading_deg"] = round(float(bearing), 1)
        except ValueError:
            pass

    speed = _child_text(positional, "speed")
    if speed is not None:
        try:
            track["speed_ms"] = round(float(speed) / 3.6, 2)  # schema unit: km/h
        except ValueError:
            pass

    date_time = _child_text(positional, "dateTime")
    if date_time:
        track["nffi_date_time"] = date_time  # schema format: YYYYMMDDhhmmss

    if unit_symbol:
        track["unit_type"] = unit_symbol  # raw 15-char APP-6(A) SIDC
        echelon = _echelon(unit_symbol)
        if echelon:
            track["nffi_echelon"] = echelon

    oper_status = _child(track_elem, "operStatusData")
    if oper_status is not None:
        alert = _child_text(oper_status, "alert")
        if alert is not None:
            track["emergency"] = alert.strip().lower() == "true"
        strength = _child_text(oper_status, "strength")
        if strength is not None:
            try:
                track["nffi_strength"] = int(strength)
            except ValueError:
                pass
        status_code = _child_text(oper_status, "statusCode")
        if status_code:
            track["nffi_status"] = status_code

    sections = (positional, identification, oper_status)
    policy = _first_attr(sections, "secPolicyName")
    if policy:
        track["nffi_sec_policy"] = policy
    classification = _first_attr(sections, "secClassification")
    if classification:
        track["nffi_sec_classification"] = classification
        # Generic keys tak_layer.py (CoT "access") and sitaware_layer.py
        # (NVG root "classification") both read — any source protocol that
        # decodes classification data sets these, not just NFFI.
        track["classification"] = classification
    category = _first_attr(sections, "secCategory")
    if category:
        track["nffi_sec_category"] = category
        track["classification_caveat"] = category  # -> CoT "caveat"

    return track


def parse_nffi(xml_bytes: bytes) -> list[dict]:
    """Parse an NFFI 1.4 XML document (NFFIMessage/track*); return track dicts."""
    try:
        root = ET.fromstring(xml_bytes)
    except (ET.ParseError, ValueError) as exc:
        # defusedxml raises DefusedXmlException (a ValueError subclass, not
        # ET.ParseError) on entity-expansion/external-reference attacks.
        print("NFFI XML parse error:", exc, flush=True)
        return []

    track_elems = [e for e in root if _local(e.tag) == "track"]
    if not track_elems and _local(root.tag) == "track":
        track_elems = [root]

    tracks = []
    for track_elem in track_elems:
        parsed = _parse_track(track_elem)
        if parsed is not None:
            tracks.append(parsed)
    return tracks


# ---------------------------------------------------------------------------
# NFFI XML builder (the reverse of parse_nffi)
# ---------------------------------------------------------------------------

def build_nffi(tracks: list[dict], version: str = "1.4", country: str = "", default_system: str = "EFDI", default_subsystem: str = "") -> bytes | None:
    """One NFFIMessage document (STANAG 5527, version 1.3 or 1.4) with one <track> per track dict, from the keys `parse_nffi` produces (lat_deg, lon_deg,
    geo_alt_m, heading_deg, speed_ms, unit_type, callsign, source_system, source_subsystem, transponder_id, nffi_date_time or ffi_time_epoch_s or _ts, emergency,
    nffi_strength, nffi_status, nffi_sec_policy/classification/category). A track with no usable position is left out; None when none is left. No framing
    (the SitaWare IP1 header is the SitaWare layer's business, layers/.../nffi_layer.py) and no TAK-only filtering: this is the generic writer."""
    if version not in ("1.3", "1.4"):
        return None
    namespace = "urn:nato:fft:protocols:nffi" + version.replace(".", "")
    ElementTree.register_namespace("", namespace)

    def sub(parent, name, text=None, **attrs):
        element = ElementTree.SubElement(parent, "{%s}%s" % (namespace, name), attrs)
        if text is not None:
            element.text = str(text)
        return element

    root = ElementTree.Element("{%s}NFFIMessage" % namespace)
    written = 0
    for track in tracks:
        try:
            lat, lon = float(track["lat_deg"]), float(track["lon_deg"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        security = {"secPolicyName": str(track.get("nffi_sec_policy") or "0"),
                    "secClassification": str(track.get("nffi_sec_classification") or track.get("classification") or "UNCLASSIFIED"),
                    "secCategory": str(track.get("nffi_sec_category") or track.get("classification_caveat") or "0")}
        node = sub(root, "track")
        positional = sub(node, "positionalData", **security)
        source = sub(positional, "trackSource")
        system = sub(source, "sourceSystem")
        if country:
            sub(system, "country", country)
        sub(system, "system", track.get("source_system") or default_system)
        sub(system, "subsystem", track.get("source_subsystem") or default_subsystem or "-")
        sub(source, "transponderId", track.get("transponder_id") or track.get("sensor_id") or track.get("callsign") or "unknown")
        when = track.get("nffi_date_time")
        if not when:
            epoch = track.get("ffi_time_epoch_s") or track.get("_ts") or time.time()
            when = datetime.fromtimestamp(float(epoch), tz=timezone.utc).strftime("%Y%m%d%H%M%S")
        sub(positional, "dateTime", when)
        coordinates = sub(positional, "coordinates")
        sub(coordinates, "latitude", round(lat, 6))
        sub(coordinates, "longitude", round(lon, 6))
        if track.get("geo_alt_m") is not None:
            sub(coordinates, "altitude", round(float(track["geo_alt_m"]), 1))
        if track.get("heading_deg") is not None:
            sub(positional, "bearing", round(float(track["heading_deg"]) % 360.0, 1))
        if track.get("speed_ms") is not None:
            sub(positional, "speed", round(max(0.0, float(track["speed_ms"])) * 3.6, 2))
        if track.get("unit_type") or track.get("callsign"):
            ident = sub(node, "identificationData", **security)
            if track.get("unit_type"):
                sub(ident, "unitSymbol", track["unit_type"])
            if track.get("callsign"):
                sub(ident, "unitShortName", track["callsign"])
        if track.get("emergency") is not None or track.get("nffi_strength") is not None or track.get("nffi_status"):
            status = sub(node, "operStatusData", **security)
            if track.get("nffi_strength") is not None:
                sub(status, "strength", int(track["nffi_strength"]))
            if track.get("nffi_status"):
                sub(status, "statusCode", track["nffi_status"])
            if track.get("emergency") is not None:
                sub(status, "alert", "true" if track["emergency"] else "false")
        written += 1
    return ElementTree.tostring(root, encoding="utf-8") if written else None


def decode(data: bytes, origin: str = "", parse=None, domain=None) -> list[tuple[dict, dict]]:
    """An NFFI document -> [(track, hints)]. No keys, no session: the route file beside this protocol decides where the result goes. ffi.py reuses this."""
    if not data or len(data) > MAX_NFFI_XML:
        return []
    return [(track, {"domain": (domain or domain_of)(track.get("unit_type"))}) for track in (parse or parse_nffi)(data)]


encode = build_nffi        # the encoder of this protocol sits in the same file

_ROOT_ELEMENT = re.compile(rb"^\s*(?:\xef\xbb\xbf)?\s*(?:<\?xml[^>]*\?>\s*)?(?:<!--(?:[^-]|-(?!->))*-->\s*)*<(?:[A-Za-z_][\w.-]*:)?([A-Za-z_][\w.-]*)", re.S)


def sniff(data: bytes, key: str = "", route: dict | None = None) -> bytes | None:
    """The bytes as this protocol's route reads them when `data` is an NFFI document (root element NFFIMessage), else None. Lets a relay
    send an unknown payload to the right decoder without knowing the protocol."""
    match = _ROOT_ELEMENT.match(data[:2048])
    return data if match and match.group(1) == b"NFFIMessage" else None
