#!/usr/bin/env python3
"""CoT (Cursor on Target) XML -> normalized tracks. Pure: no Zenoh, sockets, keys, roots, env or state paths.

`decode(data, origin)` is the translator contract: one CoT event in, `[(record, hints)]` out (hints: domain, affiliation, entity, which the route
turns into the object key). Only atoms (a-<affiliation>-...: a position or a marker) with a real position are tracks; tasking, deletion, drawings and
chat are not. `drawing(event)` (opt-in, the TAK bridge's own feed) reads a drawing-tool shape as an overlay track and `deleted_uid(event)` a delete. The frame is parsed without resolving entities or DTDs. A frame this pod itself exported (detail/efdi role fabric-export) is dropped so
it cannot come back as a second object. `normalize` is also what the TAK bridge uses for its own inbound feed.

`sniff(data, key, route)` says whether a payload is a CoT event, so the relay can start the route for a peer that sends CoT.

`split_frames(buffer)` takes whole events off a byte stream (TAK Server's stream, a sensor's TCP stream, a datagram with several events).
`new_decoder(options)`: with the `sensor` option (route `cot-in`, CoT straight from a sensor) the origin is the sensor's name and goes in front of
every uid, so two sensors that number their tracks alike never share a marker.
"""
from __future__ import annotations

import hashlib
import ipaddress
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException

DEFAULT_DOMAIN = "air"
_COT_ROOT = re.compile(rb"\s*(<\?xml[^>]*\?>\s*)?<event[\s>]")
MAX_EVENT_BYTES = 4 * 1024 * 1024                            # a stream with no </event> this long is not CoT: drop it rather than grow
UNNAMED_SENSOR = "cot-in"                                    # what a sensor with no allow-list name is called: never its address


def _base(source: str, uid: str, **fields) -> dict[str, object]:
    return {"_ts": time.time(), "_src": source, "uid": uid, **fields}


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(parent: ET.Element | None, name: str) -> ET.Element | None:
    if parent is None:
        return None
    for item in parent:
        if _local_name(item.tag) == name:
            return item
    return None


def _text(value: str | None, limit: int = 256) -> str | None:
    if value is None:
        return None
    text = " ".join(value.split())
    return text[:limit] if text else None


def _to_float(value: str | None) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_time(value: str | None) -> float | None:
    if not value:
        return None
    try:
        ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts.timestamp()


def _describe_detail(detail: ET.Element | None) -> dict[str, object]:
    if detail is None:
        return {}
    out: dict[str, object] = {}
    links: list[dict[str, str]] = []
    for child in detail:
        name = _local_name(child.tag)
        attrs = {k: v for k, v in child.attrib.items() if v}
        text = _text(child.text)
        if name == "contact":
            if attrs.get("callsign"):
                out["callsign"] = attrs["callsign"]
            if attrs.get("endpoint"):
                out["endpoint"] = attrs["endpoint"]
            if attrs.get("device"):
                out["tak_device"] = attrs["device"]
            if attrs.get("platform"):
                out["tak_platform"] = attrs["platform"]
        elif name == "__group":
            if attrs.get("role"):
                out["tak_role"] = attrs["role"]
            if attrs.get("name"):
                out["tak_team"] = attrs["name"]
        elif name == "takv":
            for key in ("platform", "device", "version", "os"):
                if attrs.get(key):
                    out[f"tak_{key}"] = attrs[key]
        elif name == "track":
            for key in ("course", "speed", "bearing", "pitch", "roll", "sin", "angle"):
                if attrs.get(key):
                    out[f"cot_{key}"] = attrs[key]
        elif name == "remarks" and text:
            out["remarks"] = text
        elif name == "link":
            link = {k: v for k, v in attrs.items() if v}
            if text:
                link["text"] = text
            if link:
                links.append(link)
        elif text or attrs:
            out[f"detail_{name}"] = attrs if attrs else text
    if links:
        out["links"] = links
    return out


def _is_fabric_reflection(event: ET.Element) -> bool:
    detail = _child(event, "detail")
    marker = _child(detail, "efdi")
    return marker is not None and marker.get("role") == "fabric-export"


# The side letters of a CoT type. s is suspect (probably enemy), a assumed friend; j (joker) and k (faker) are our own playing the enemy in an
# exercise: red like the enemy they play, and `exercise` on the track puts the word in the name. p (pending) and the rest stay unknown.
_SIDES = {"f": "friendly", "a": "friendly", "h": "hostile", "s": "hostile", "j": "hostile", "k": "hostile", "n": "neutral", "u": "unknown"}


def _side_letter(cot_type: str) -> str:
    return (cot_type.split("-") + [""])[1].lower()


def _affiliation_from_cot(cot_type: str) -> str:
    return _SIDES.get(_side_letter(cot_type), "unknown")


def _domain_from_cot(cot_type: str, default: str = DEFAULT_DOMAIN) -> str:
    parts = cot_type.split("-")
    if len(parts) < 3:
        return default
    return _BATTLE_DIMENSIONS.get(parts[2].upper(), "land")   # a stated dimension we do not know is never an aircraft


# MIL-STD-2525 battle dimensions: U is subsurface, F special operations forces.
_BATTLE_DIMENSIONS = {"A": "air", "G": "land", "S": "sea", "U": "sea", "P": "space", "F": "land"}
# Details that only name who made or sent the event.
_NAMING_DETAILS = frozenset({"detail_uid", "detail_creator", "detail___chat", "detail_marti"})
_NAMING_ATTRIBUTE = re.compile(r"callsign|name|droid", re.I)


def _detail_words(detail: dict[str, object]) -> str:
    """The structured detail of an event (element names and their attributes). Free text (remarks, call signs, links) decides nothing: a
    user writing "enemy vehicle seen" is not a vehicle."""
    words = []
    for key, value in detail.items():
        if not key.startswith("detail_") or key in _NAMING_DETAILS:
            continue
        words.append(key)
        if isinstance(value, dict):
            words.extend(str(item) for name, item in value.items() if not _NAMING_ATTRIBUTE.search(name))
    return " ".join(words).upper()


def _entity_from_cot(domain: str, cot_type: str, detail: dict[str, object]) -> str:
    cot_upper, words = cot_type.upper(), _detail_words(detail)
    if domain == "air":
        if "Q" in cot_upper or "UAV" in cot_upper or "UAV" in words:
            return "uav"
        return "aircraft"
    if domain == "land":
        # what TAK says the thing is: a device (phone, drone tablet, WinTAK laptop) is an "eud" unless its role or own type says HQ or
        # vehicle; a placed marker goes by its type (2525B: G-U-H HQ component, G-E-V vehicle, G-E-S sensor, G-E equipment, G-I installation)
        parts = cot_upper.split("-")
        if parts[2:5] == ["G", "U", "H"] or str(detail.get("tak_role") or "").strip().lower() == "hq":
            return "hq"
        if "-E-V" in cot_upper or "VEHICLE" in words:
            return "vehicle"
        if any(detail.get(key) for key in ("tak_platform", "tak_device", "tak_team", "tak_role")):
            return "eud"
        if "-E-S" in cot_upper or "SENSOR" in words:
            return "sensor"
        if parts[2:4] == ["G", "E"]:
            return "equipment"
        if parts[2:4] == ["G", "I"]:
            return "installation"
        return "unit"
    if domain == "sea":
        return "vessel"
    if domain == "space":
        return "satellite"
    return "track"


def _parse_event_xml(xml: str) -> ET.Element | None:
    """Parse an untrusted CoT frame without resolving entities or DTDs."""

    try:
        return SafeET.fromstring(xml)
    except (SafeET.ParseError, DefusedXmlException):
        return None


def normalize(event: ET.Element, source: str = "cot", ingress: str = "cot", default_domain: str = DEFAULT_DOMAIN) -> dict[str, object] | None:
    """The normalized track record of one CoT atom (a position or marker), or None when it is not one. No topic: the caller places it."""
    uid = _text(event.get("uid")) or _text(event.get("UID")) or _text(event.get("id"))
    cot_type = _text(event.get("type")) or ""
    how = _text(event.get("how"))
    cot_time = _text(event.get("time"))
    cot_start = _text(event.get("start"))
    cot_stale = _text(event.get("stale"))

    # TAK Server broadcasts a client's own CoT back over that client's receive
    # stream. tak_layer marks those frames explicitly. Keep the exact frame on
    # the raw audit topic, but do not turn that reflected copy into a second
    # normalized object. Unmarked TAK objects remain valid regardless of UID.
    if _is_fabric_reflection(event):
        return None
    # Only atoms (a-<affiliation>-...: a position or a marker) are tracks. Tasking and deletion frames (t-x-...), drawings and chat
    # are not, and would show up as ghost aircraft; the raw topic keeps every frame.
    if not cot_type.startswith("a-"):
        return None

    point = _child(event, "point")
    if point is None and uid is None and not cot_type:
        return None

    detail = _child(event, "detail")
    detail_map = _describe_detail(detail)

    record = _base(
        source,
        uid
        or hashlib.sha1(
            ET.tostring(event, encoding="utf-8"), usedforsecurity=False
        ).hexdigest()[:16],
        _ingress=ingress,
        cot_type=cot_type or None,
        cot_how=how or None,
        cot_time=cot_time,
        cot_start=cot_start,
        cot_stale=cot_stale,
        cot_detail=detail_map if detail_map else None,
    )

    if detail_map.get("callsign"):
        record["callsign"] = detail_map["callsign"]            # the name the user chose: the label of its marker
    if detail_map.get("tak_role"):
        record["tak_role"] = detail_map["tak_role"]
    for key in ("tak_platform", "tak_device"):       # only a real TAK client reports its device: a user, not a placed marker
        if detail_map.get(key):
            record[key] = detail_map[key]
    if detail_map.get("tak_team"):
        record["tak_team"] = detail_map["tak_team"]
    if cot_time:
        record["cot_time_epoch_s"] = _parse_time(cot_time)
    if cot_start:
        record["cot_start_epoch_s"] = _parse_time(cot_start)
    if cot_stale:
        stale_epoch = _parse_time(cot_stale)
        if stale_epoch is not None:
            record["cot_stale_epoch_s"] = stale_epoch
            now = time.time()
            record["stale_s"] = max(1.0, stale_epoch - now)

    if point is not None:
        lat = _to_float(point.get("lat"))
        lon = _to_float(point.get("lon"))
        if lat == 0.0 and lon == 0.0:
            return None                  # TAK's "no position": a client with no GPS fix reports 0,0, which is not a place
        if lat is not None and lon is not None:
            record["lat_deg"] = lat
            record["lon_deg"] = lon
            record["lat"] = lat
            record["lon"] = lon
        # 9999999 is CoT's "unknown" for all three
        hae, ce, le = (value if value is not None and abs(value) < 9_999_998 else None
                       for value in (_to_float(point.get(name)) for name in ("hae", "ce", "le")))
        if hae is not None:
            record["alt_m"] = record["geo_alt_m"] = hae
        if ce is not None:
            record["ce_m"] = ce
        if le is not None:
            record["le_m"] = le

    track = _child(detail, "track")
    if track is not None:
        course = _to_float(track.get("course") or track.get("bearing"))
        speed = _to_float(track.get("speed"))
        if course is not None:
            record["heading_deg"] = course
        if speed is not None:
            record["speed_ms"] = speed

    domain = _domain_from_cot(cot_type, default_domain)
    affiliation = _affiliation_from_cot(cot_type)
    entity = _entity_from_cot(domain, cot_type, detail_map)
    record["cot_domain"] = domain
    record["cot_affiliation"] = affiliation
    record["cot_entity"] = entity
    if _side_letter(cot_type) in ("j", "k"):
        record["exercise"] = True

    return record


DRAWING_TYPES = ("u-d-f", "u-d-r", "u-d-c-c", "u-d-c-e")     # line/polygon/freehand, rectangle, circle, ellipse (u-d-f-m is a u-d-f)
OVERLAY_HINTS = {"domain": "land", "affiliation": "unknown", "entity": "overlay"}
DRAWING_LIFE_S = 86400.0      # a drawing lives until it is deleted: TAK's stale is not its life (iTAK sends start + 2 min, already past)


def _argb(value: str | None) -> tuple[str | None, float | None]:
    """TAK's colour (a signed 32-bit ARGB integer) as (#RRGGBB, opacity 0-1), or (None, None)."""
    try:
        number = int(float(value)) & 0xFFFFFFFF
    except (TypeError, ValueError, OverflowError):
        return None, None
    return "#{:06X}".format(number & 0xFFFFFF), round(((number >> 24) & 0xFF) / 255, 3)


def _link_points(detail: ET.Element | None) -> list:
    from protocols.vendors.random.shapes import thin, valid_point
    points = []
    for item in detail if detail is not None else []:
        if _local_name(item.tag) != "link" or not item.get("point"):
            continue
        parts = item.get("point", "").split(",")
        lat, lon = _to_float(parts[0]), _to_float(parts[1]) if len(parts) > 1 else None
        if valid_point(lon, lat):
            points.append([round(lon, 6), round(lat, 6)])
    return thin(points)


def drawing(event: ET.Element, source: str = "tak", ingress: str = "tak_server") -> dict[str, object] | None:
    """A TAK drawing-tool shape (DRAWING_TYPES) as an overlay track: the same record the NVG import makes for a SitaWare drawing
    (`geometry`, `shape_style: overlay`, the user's own `shape_*` colours), so both C2s draw it with no new code in the layers. A
    circle, ellipse or rectangle becomes a closed ring. None for anything else, and for a drawing this system itself exported (the
    fabric-export marker), so EFDI's own zones and borders never come back. Opt-in: `decode` still reads atoms only."""
    from protocols.vendors.random.shapes import centre, ellipse_ring, valid_point
    if _is_fabric_reflection(event):
        return None
    cot_type = _text(event.get("type")) or ""
    if not (cot_type.startswith("u-d-f") or cot_type in DRAWING_TYPES):
        return None
    uid = _text(event.get("uid"))
    if not uid:
        return None
    detail = _child(event, "detail")
    if cot_type.startswith("u-d-c-"):
        point, ellipse = _child(event, "point"), _child(_child(detail, "shape"), "ellipse")
        if point is None or ellipse is None:
            return None
        lat, lon = _to_float(point.get("lat")), _to_float(point.get("lon"))
        major, minor = _to_float(ellipse.get("major")), _to_float(ellipse.get("minor"))
        ring = ellipse_ring(lon, lat, major, minor if minor else major, _to_float(ellipse.get("angle")) or 0.0) \
            if valid_point(lon, lat) and major else None
        if ring is None:
            return None
        geometry = {"type": "Polygon", "coordinates": [ring]}
    else:
        points = _link_points(detail)
        closed = cot_type == "u-d-r" or (len(points) >= 4 and points[0] == points[-1])
        if closed and len(points) >= 3:
            ring = points if points[0] == points[-1] else points + [points[0]]
            geometry = {"type": "Polygon", "coordinates": [ring]}
        elif len(points) >= 2 and not closed:
            geometry = {"type": "LineString", "coordinates": points}
        else:
            return None
    coordinates = geometry["coordinates"][0] if geometry["type"] == "Polygon" else geometry["coordinates"]
    anchor = centre(coordinates)
    detail_map = _describe_detail(detail)
    record = _base(source, uid, _ingress=ingress, type="tak_overlay", sidc="", cot_type=cot_type,
                   callsign=_text(str(detail_map.get("callsign") or ""), 128) or uid,
                   lon_deg=anchor[0], lat_deg=anchor[1], geometry=geometry, shape_style="overlay")
    stale = _parse_time(_text(event.get("stale")))
    record["stale_s"] = max(DRAWING_LIFE_S, (stale - time.time()) if stale else 0.0)
    for name, colour_key, opacity_key in (("strokeColor", "shape_stroke", "shape_stroke_opacity"),
                                          ("fillColor", "shape_fill", "shape_fill_opacity")):
        element = _child(detail, name)
        colour, opacity = _argb(element.get("value")) if element is not None else (None, None)
        if name == "strokeColor" and colour and opacity == 0:
            opacity = 1.0                          # iTAK sends its default black as 0: a line the user sees, never an invisible one
        if colour and opacity and (geometry["type"] == "Polygon" or name == "strokeColor"):   # a line, or a 0 fill, has no fill
            record[colour_key], record[opacity_key] = colour, opacity
    element = _child(detail, "strokeWeight")
    weight = _to_float(element.get("value")) if element is not None else None
    if weight is not None and 0 < weight <= 50:
        record["shape_stroke_width"] = round(weight, 1)
    return record


def deleted_uid(event: ET.Element) -> str | None:
    """The uid a TAK delete (t-x-d-d) removes, or None: the link that names it, as a TAK client sends when a user deletes a shape."""
    if (_text(event.get("type")) or "") != "t-x-d-d":
        return None
    detail = _child(event, "detail")
    for item in detail if detail is not None else []:
        if _local_name(item.tag) == "link" and item.get("uid"):
            return _text(item.get("uid"))
    return None


def decode(data: bytes, origin: str = "") -> list:
    """[(record, hints)] for one CoT event; [] when it is not a track."""
    event = _parse_event_xml(data.decode("utf-8", "replace"))
    if event is None:
        return []
    record = normalize(event, source=origin or "cot", ingress="cot")
    if record is None:
        return []
    return [(record, {"domain": record["cot_domain"], "affiliation": record["cot_affiliation"], "entity": record["cot_entity"]})]


def sniff(data: bytes, key: str = "", route: dict | None = None) -> bytes | None:
    """The bytes as this protocol's route reads them when `data` is a CoT event (root element event), else None."""
    return data if _COT_ROOT.match(data[:512]) else None


def split_frames(buffer: bytearray) -> list[bytes]:
    """Whole <event>...</event> frames off the front of a CoT stream buffer, each exactly as received (an XML prolog between events is dropped)."""
    frames = []
    while True:
        start = buffer.find(b"<event")
        if start < 0:
            del buffer[:-64]                         # keep a tail that may hold the start of "<event"
            return frames
        end = buffer.find(b"</event>", start)
        if end < 0:
            del buffer[:start]
            if len(buffer) > MAX_EVENT_BYTES:
                del buffer[:]
            return frames
        inner = buffer.find(b"<event", start + 6, end)
        if inner >= 0 and buffer[inner + 6:inner + 7] in (b" ", b">", b"\t", b"\n", b"\r"):
            del buffer[:inner]                       # the first one had no end of its own (<event .../> holds nothing we read): start at the next
            continue
        stop = end + len(b"</event>")
        frames.append(bytes(buffer[start:stop]))
        del buffer[:stop]


def _is_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return False


class _Decoder:
    """A route's decoder. Without options it is `decode`. With `sensor` the origin names the sensor (the listener's allow-list name, or the
    key segment): `_src` is `cot:<name>` and the uid is `<name>-<uid>`. An address is never put in a record: an unnamed sensor is UNNAMED_SENSOR."""

    def __init__(self, options: dict) -> None:
        self.sensor = str(options.get("sensor", "")).lower() in ("1", "true", "yes")

    def decode(self, data: bytes, origin: str = "") -> list:
        if not self.sensor:
            return decode(data, origin)
        name = origin if origin and not _is_address(origin) else UNNAMED_SENSOR
        out = decode(data, "cot:" + name)
        for record, _hints in out:
            record["uid"] = "{}-{}".format(name, record["uid"])
        return out


def new_decoder(options: dict) -> _Decoder:
    return _Decoder(options)
