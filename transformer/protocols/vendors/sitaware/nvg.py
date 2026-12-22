#!/usr/bin/env python3
"""NVG 2.0 XML -> normalized tracks. Pure: no Zenoh, sockets, keys, roots, env or state paths.

`decode(data, origin)` is the translator contract: one NVG document in, `[(record, hints)]` out (hints: domain, affiliation, entity, which the route turns
into the object key). Points (a unit or marker with an APP-6 symbol) become tracks; polygons and polylines become `nvg_overlay` tracks with the partner's own
geometry and colours. Objects whose uri starts with `urn:efdi:` are what this system itself pushed to that SitaWare and are dropped (the echo guard), and every
track carries `_ingress: sitaware_nvg`. The XML is parsed with defusedxml, so a DOCTYPE or entity declaration is refused and a hostile document cannot expand
into memory. `parse_nvg` is also what the SitaWare NVG import bridge uses for its HTTP export; speed in NVG is knots, course is degrees.

`sniff(data, key, route)` says whether a payload is an NVG document (root element nvg), so the relay can start the route for a peer that sends NVG.
"""
from __future__ import annotations

import math
import re
import time

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException

KNOTS_TO_MS = 0.514444
SOURCE_PREFIX = "sitaware-nvg-"
INGRESS_TAG = "sitaware_nvg"
SKIP_URI_PREFIXES = ("urn:efdi:",)
_NVG_ROOT = re.compile(rb"\s*(<\?xml[^>]*\?>\s*)?<([A-Za-z_][\w.-]*:)?nvg[\s>]")
_AFF_SLUG = {"F": "friendly", "A": "friendly", "H": "hostile", "S": "hostile", "J": "hostile", "K": "hostile",
             "N": "neutral", "L": "neutral", "U": "unknown", "P": "unknown", "O": "unknown"}
_DIM_TOPIC = {"A": ("air", "aircraft"), "G": ("land", "unit"), "S": ("sea", "vessel"), "U": ("sea", "vessel"),
              "P": ("space", "satellite"), "F": ("land", "unit")}

_AFFILIATION_LETTER = {"2": "F", "3": "F", "4": "N", "5": "H", "6": "H"}
# symbol set -> battle dimension letter (01/02 air, 05/06 space, 30/36 sea surface, 35 subsurface, the rest land)
_DIMENSION_LETTER = {"01": "A", "02": "A", "05": "P", "06": "P", "30": "S", "36": "S", "35": "U"}


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _topic_sidc(code: str) -> str:
    """A 15-character letter-style SIDC for the topic builder, from a letter code (kept) or an APP-6(D) number."""
    code = (code or "").strip()
    if len(code) >= 20 and code.isdigit():
        return "S{}{}-----------".format(
            _AFFILIATION_LETTER.get(code[3], "U"), _DIMENSION_LETTER.get(code[4:6], "G"))
    return code


MAX_SHAPE_VERTICES = 400
SHAPE_STALE_S = 180
_COLOR_NAMES = {
    "red": "#FF0000", "green": "#00A000", "blue": "#0000FF", "yellow": "#FFFF00", "orange": "#FFA500", "white": "#FFFFFF",
    "black": "#000000", "gray": "#808080", "grey": "#808080", "cyan": "#00FFFF", "magenta": "#FF00FF",
}


def _hex_color(value: str | None) -> str | None:
    """Return #RRGGBB for NVG CSS colors, including alpha-bearing RGB and hex forms."""
    value = (value or "").strip().lower()
    if value in _COLOR_NAMES:
        return _COLOR_NAMES[value]
    if value.startswith(("rgb(", "rgba(")) and value.endswith(")"):
        start = 5 if value.startswith("rgba(") else 4
        try:
            parts = [part.strip() for part in value[start:-1].split(",")]
            channels = [round(float(part[:-1]) * 2.55) if part.endswith("%") else int(part) for part in parts[:3]]
        except (ValueError, IndexError, OverflowError):       # rgb(1e999%,...) is infinite
            return None
        if len(channels) == 3 and all(0 <= channel <= 255 for channel in channels):
            return "#{:02X}{:02X}{:02X}".format(*channels)
    if len(value) in (4, 5) and value[0] == "#" and all(c in "0123456789abcdef" for c in value[1:]):
        value = "#" + "".join(c * 2 for c in value[1:])
    if len(value) == 9 and value[0] == "#" and all(c in "0123456789abcdef" for c in value[1:]):
        value = value[:7]                  # CSS #RRGGBBAA; opacity has its own NVG style field
    if len(value) == 7 and value[0] == "#" and all(c in "0123456789abcdef" for c in value[1:]):
        return value.upper()
    return None


def _css(style: str) -> dict:
    """The `stroke:#f00;fill:none;...` declarations of an NVG style attribute."""
    out = {}
    for part in (style or "").split(";"):
        key, _, val = part.partition(":")
        if key.strip() and val.strip():
            out[key.strip().lower()] = val.strip()
    return out


def _points(attr: str) -> list:
    """[lon, lat] pairs from an NVG `points` attribute ("lon,lat lon,lat ..."), invalid pairs dropped, thinned to
    MAX_SHAPE_VERTICES with the first and last kept."""
    pairs = []
    for item in (attr or "").split():
        lon, _, lat = item.partition(",")
        x, y = _finite(lon), _finite(lat)
        if x is not None and y is not None and -180 <= x <= 180 and -90 <= y <= 90:
            pairs.append([round(x, 6), round(y, 6)])
    if len(pairs) > MAX_SHAPE_VERTICES:
        step = (len(pairs) - 1) / (MAX_SHAPE_VERTICES - 1)
        pairs = [pairs[round(i * step)] for i in range(MAX_SHAPE_VERTICES)]
    return pairs


def _shape_track(element, kind: str, source: str, namespace: str, now: float) -> dict | None:
    """A track for an NVG polygon or polyline: geometry and the partner's own style, no marker symbol."""
    points = _points(element.get("points", ""))
    if len(points) < (3 if kind == "polygon" else 2):
        return None
    if kind == "polygon":
        ring = points + [points[0]] if points[0] != points[-1] else points
        return _overlay(element, {"type": "Polygon", "coordinates": [ring]}, source, namespace, now)
    return _overlay(element, {"type": "LineString", "coordinates": points}, source, namespace, now)


def _round_track(element, kind: str, source: str, namespace: str, now: float) -> dict | None:
    """A track for an NVG arc (an open line), circle (cx, cy, r in metres) or ellipse (cx, cy, rx, ry, rotation): a closed ring, because not every C2
    draws a circle (TAK's drawing-tool polygon is what WinTAK draws reliably)."""
    from protocols.vendors.random.shapes import ellipse_arc, ellipse_ring
    cx, cy = _finite(element.get("cx")), _finite(element.get("cy"))
    if kind == "arc":                       # an open line along part of an ellipse (SitaWare's drawn line)
        values = [_finite(element.get(key)) for key in ("rx", "ry", "startangle", "endangle")]
        line = ellipse_arc(cx, cy, values[0], values[1], _finite(element.get("rotation")) or 0.0, values[2], values[3]) \
            if None not in (cx, cy, *values) else None
        return None if line is None else _overlay(element, {"type": "LineString", "coordinates": line}, source, namespace, now)
    if kind == "arcband":                   # a ring sector between minr and maxr
        from protocols.vendors.random.shapes import band_ring
        values = [_finite(element.get(key)) for key in ("maxr", "startangle", "endangle")]
        ring = band_ring(cx, cy, _finite(element.get("minr")) or 0.0, values[0], values[1], values[2]) \
            if None not in (cx, cy, *values) else None
        return None if ring is None else _overlay(element, {"type": "Polygon", "coordinates": [ring]}, source, namespace, now)
    if kind == "circle":
        semi_major = semi_minor = _finite(element.get("r"))
        rotation = 0.0
    else:
        # as for its arc: SitaWare's ry lies along the rotation bearing and rx across it
        semi_major, semi_minor, rotation = _finite(element.get("ry")), _finite(element.get("rx")), _finite(element.get("rotation")) or 0.0
    ring = ellipse_ring(cx, cy, semi_major, semi_minor, rotation) if None not in (cx, cy, semi_major, semi_minor) else None
    return None if ring is None else _overlay(element, {"type": "Polygon", "coordinates": [ring]}, source, namespace, now)


_SHAPE_WORD = {"circle": "circle", "ellipse": "ellipse"}


def _shape_name(element, polygon: bool) -> str:
    """What a C2 shows as the shape's name: its NVG label, else the title in its metadata, else the kind of shape. Never the object URI
    (SitaWare's is an internal id such as systematic:default:<uuid>#<uuid>; it stays only in the uid)."""
    title = next((child.text for child in element.iter() if _local(child.tag) == "title" and (child.text or "").strip()), "")
    word = _SHAPE_WORD.get(_local(element.tag), "area" if polygon else "line")
    return (_own_label(element) or title.strip() or _standard_name(element) or "SitaWare " + word)[:80]


def _standard_name(element) -> str:
    """The APP-6(D) name of a control measure (symbol set 25) from its entity code: "Fix", "Target Reference Point"; "" otherwise."""
    from protocols.vendors.sitaware.app6d_control_measures import NAMES
    code = element.get("symbol", "").split(":", 1)[-1].strip()
    return NAMES.get(code[10:16], "") if len(code) >= 20 and code.isdigit() and code[4:6] == "25" else ""


def _is_control_measure(code: str) -> bool:
    """An APP-6(D) control measure (symbol set 25) or a 2525B/C tactical graphic (scheme letter G): drawn, not a unit or a track."""
    code = (code or "").strip().upper()
    return (len(code) >= 20 and code.isdigit() and code[4:6] == "25") or (len(code) >= 10 and code[0] == "G")


def _own_label(element) -> str:
    """The element's label, unless SitaWare only copied its symbol code there (an unnamed tactical graphic)."""
    label = element.get("label", "").strip()
    return "" if label and (label == element.get("symbol", "").strip() or label.split(":", 1)[0] in ("app06", "2525b", "2525c", "2525d", "app6a", "app6b")) else label


# The line colour of an APP-6 tactical graphic that carries no style of its own, by its standard identity (friend, hostile, neutral, other)
_IDENTITY_STROKE = {"F": "#0080FF", "H": "#FF0000", "N": "#00A000"}


def _graphic_track(element, source: str, namespace: str, now: float) -> dict | None:
    """A track for an NVG multipoint: an APP-6 tactical graphic (SitaWare's Fix, Axis of Advance and the like) as its control points.
    TAK cannot draw the graphic itself, so it is a line through those points, named after it, in its affiliation colour."""
    points = _points(element.get("points", ""))
    if len(points) < 2:
        return None
    return _overlay(element, {"type": "LineString", "coordinates": points}, source, namespace, now)


def _corridor_track(element, source: str, namespace: str, now: float) -> dict | None:
    """A track for an NVG corridor (a centre line and its total width in metres): its outline as a closed shape."""
    from protocols.vendors.random.shapes import corridor_ring
    ring = corridor_ring(_points(element.get("points", "")), _finite(element.get("width")))
    return None if ring is None else _overlay(element, {"type": "Polygon", "coordinates": [ring]}, source, namespace, now)


def _text_track(element, source: str, namespace: str, now: float) -> dict | None:
    """A track for an NVG text (SitaWare's Text Area): its words at its point, drawn in TAK as a text label, not as a symbol."""
    lon, lat = _finite(element.get("x")), _finite(element.get("y"))
    raw_id = element.get("uri", "") or element.get("label", "")
    words = " ".join("".join(child.itertext()) for child in element if _local(child.tag) == "content").strip()
    words = words or element.get("label", "").strip()
    if lon is None or lat is None or not -180 <= lon <= 180 or not -90 <= lat <= 90 or not raw_id or not words:
        return None
    return {"_ts": now, "_src": source, "_ingress": INGRESS_TAG, "uid": "{}:{}".format(namespace, raw_id), "callsign": words[:80],
            "type": "nvg_text", "sidc": "", "lat_deg": round(lat, 6), "lon_deg": round(lon, 6), "stale_s": SHAPE_STALE_S}


def _drawn(root, depth: int = 0):
    """The drawn items of an NVG document: a group (`g`, may hold groups) and a composite (SitaWare's Route: its line and its Start/End points)
    opened into their parts."""
    for element in root:
        if _local(element.tag) == "g":
            if depth < 16:
                yield from _drawn(element, depth + 1)
        elif _local(element.tag) == "composite":
            for part in element:
                if _local(part.tag) == "point" and not part.get("symbol"):
                    continue                    # a route's Start/End point: the line shows the route
                yield part
        else:
            yield element


def _overlay(element, geometry: dict, source: str, namespace: str, now: float) -> dict | None:
    """The overlay track of one drawn NVG shape: its geometry and the partner's own stroke and fill (a line has no fill)."""
    from protocols.vendors.random.shapes import centre
    raw_id = element.get("uri", "") or element.get("label", "")
    if not raw_id:
        return None
    css = _css(element.get("style", ""))
    polygon = geometry["type"] == "Polygon"
    anchor = centre(geometry["coordinates"][0] if polygon else geometry["coordinates"])
    track = {
        "_ts": now, "_src": source, "_ingress": INGRESS_TAG, "uid": "{}:{}".format(namespace, raw_id),
        "callsign": _shape_name(element, polygon), "type": "nvg_overlay", "sidc": "",
        "lon_deg": round(anchor[0], 6), "lat_deg": round(anchor[1], 6), "geometry": geometry,
        "shape_style": "overlay", "stale_s": SHAPE_STALE_S,
    }
    stroke = _hex_color(css.get("stroke"))
    if not stroke and element.get("symbol"):        # a tactical graphic with no style of its own: its affiliation colour, and the
        stroke = _IDENTITY_STROKE.get(_topic_sidc(element.get("symbol", "").split(":", 1)[-1]).upper()[1:2], "#FFFF00")
        if _finite(css.get("stroke-width")) is None:  # thin line SitaWare draws it with (TAK's own fallback is 2, too thick in iTAK)
            track["shape_stroke_width"] = 1.0
    if not stroke and not element.get("style"):      # no style and no symbol (SitaWare's Axis of Advance): SitaWare's default blue
        stroke = _IDENTITY_STROKE["F"]
    if stroke:
        track["shape_stroke"] = stroke
    fill, fill_opacity = (_hex_color(css.get("fill")), _finite(css.get("fill-opacity"))) if polygon else (None, None)
    for key, value in (("shape_stroke_opacity", _finite(css.get("stroke-opacity"))),
                       ("shape_stroke_width", _finite(css.get("stroke-width"))),
                       ("shape_fill", fill), ("shape_fill_opacity", fill_opacity)):
        if value is not None:
            track[key] = value
    return track


def _finite(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def parse_nvg(body: bytes, source: str, now: float | None = None,
              skip_prefixes: tuple = SKIP_URI_PREFIXES, shapes: bool = False) -> tuple[list[dict], dict]:
    """Tracks from the points of an NVG document, and counts of what was seen and left out.

    defusedxml refuses a DOCTYPE or entity declaration, so a hostile export cannot expand into memory."""
    now = time.time() if now is None else now
    namespace = source[len(SOURCE_PREFIX):] if source.startswith(SOURCE_PREFIX) else source
    root = SafeET.fromstring(body)
    counts = {"objects": 0, "points": 0, "shapes": 0, "echo": 0, "other_shapes": 0, "bad": 0}
    tracks: list[dict] = []
    for element in _drawn(root):
        kind = _local(element.tag)
        if kind == "metadata":
            continue
        counts["objects"] += 1
        if kind in ("polygon", "polyline", "arrow", "text", "corridor", "multipoint") and shapes:
            if element.get("uri", "").startswith(skip_prefixes):
                counts["echo"] += 1
                continue
            shape = (_text_track(element, source, namespace, now) if kind == "text" else
                     _corridor_track(element, source, namespace, now) if kind == "corridor" else
                     _graphic_track(element, source, namespace, now) if kind == "multipoint" else   # an arrow is drawn as its line
                     _shape_track(element, "polygon" if kind == "polygon" else "polyline", source, namespace, now))
            if shape is None:
                counts["bad"] += 1
            else:
                counts["shapes"] += 1
                tracks.append(shape)
            continue
        if kind in ("circle", "ellipse", "arc", "arcband") and shapes:
            if element.get("uri", "").startswith(skip_prefixes):
                counts["echo"] += 1
                continue
            shape = _round_track(element, kind, source, namespace, now)
            if shape is None:
                counts["bad"] += 1
            else:
                counts["shapes"] += 1
                tracks.append(shape)
            continue
        if kind != "point":
            counts["other_shapes"] += 1
            continue
        counts["points"] += 1
        uri = element.get("uri", "")
        if uri.startswith(skip_prefixes):
            counts["echo"] += 1
            continue
        lat, lon = _finite(element.get("y")), _finite(element.get("x"))
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            counts["bad"] += 1
            continue
        symbol = element.get("symbol", "")
        code = symbol.split(":", 1)[1] if ":" in symbol else symbol
        label = element.get("label", "").strip()
        raw_id = uri or label
        if not raw_id:
            counts["bad"] += 1
            continue
        uid = "{}:{}".format(namespace, raw_id)
        if shapes and _is_control_measure(code):    # a tactical point (Coordinating Point, TRP): a named mark, not a unit
            tracks.append({"_ts": now, "_src": source, "_ingress": INGRESS_TAG, "uid": uid, "type": "nvg_mark", "sidc": "",
                           "callsign": (_own_label(element) or _standard_name(element) or "SitaWare point")[:80],
                           "lat_deg": round(lat, 6), "lon_deg": round(lon, 6),
                           "shape_stroke": _IDENTITY_STROKE.get(_topic_sidc(code).upper()[1:2], "#FFFF00"),   # affiliation colour
                           "stale_s": SHAPE_STALE_S})
            continue
        track = {
            "_ts": now, "_src": source, "_ingress": INGRESS_TAG, "uid": uid, "callsign": _own_label(element) or raw_id,
            "lat_deg": round(lat, 6), "lon_deg": round(lon, 6), "sidc": code,
        }
        course = _finite(element.get("course"))
        if course is not None:
            track["heading_deg"] = round(course % 360.0, 1)
        speed = _finite(element.get("speed"))
        if speed is not None and speed >= 0:
            track["speed_ms"] = round(speed * KNOTS_TO_MS, 2)
        tracks.append(track)
    return tracks, counts

def hints_for(track: dict) -> dict:
    """What a track says about itself for the object key: domain, affiliation and entity from its symbol (an overlay is a land `overlay`)."""
    if track.get("type") in ("nvg_overlay", "nvg_text", "nvg_mark"):
        return {"domain": "land", "affiliation": "unknown", "entity": "overlay"}
    sidc = _topic_sidc(track.get("sidc", "")).upper()           # by position: a `*` or `-` in it is a place left open, not padding
    if len(sidc) < 3:
        return {"domain": "land", "affiliation": "unknown", "entity": "unit"}
    domain, entity = _DIM_TOPIC.get(sidc[2], ("land", "unit"))
    return {"domain": domain, "affiliation": _AFF_SLUG.get(sidc[1], "unknown"), "entity": entity}


def decode(data: bytes, origin: str = "") -> list:
    """[(record, hints)] for one NVG document, shapes included; [] when it is not readable NVG."""
    try:
        tracks, _ = parse_nvg(data, SOURCE_PREFIX + (origin or "nvg"), shapes=True)
    except (DefusedXmlException, ValueError, SyntaxError):
        return []
    return [(track, hints_for(track)) for track in tracks]


def sniff(data: bytes, key: str = "", route: dict | None = None) -> bytes | None:
    """The bytes as this protocol's route reads them when `data` is an NVG document (root element nvg), else None."""
    return data if _NVG_ROOT.match(data[:512]) else None

