#!/usr/bin/env python3
"""CoT (Cursor on Target) XML -> normalized tracks. Pure: no Zenoh, sockets, keys, roots, env or state paths.

`decode(data, origin)` is the translator contract: one CoT event in, `[(record, hints)]` out (hints: domain, affiliation, entity, which the route
turns into the object key). Only atoms (a-<affiliation>-...: a position or a marker) with a real position are tracks; tasking, deletion, drawings and
chat are not. The frame is parsed without resolving entities or DTDs. A frame this pod itself exported (detail/efdi role fabric-export) is dropped so
it cannot come back as a second object. `normalize` is also what the TAK bridge uses for its own inbound feed.

`sniff(data, key, route)` says whether a payload is a CoT event, so the relay can start the route for a peer that sends CoT.

`split_frames(buffer)` takes whole events off a byte stream (TAK Server's stream, a sensor's TCP stream, a datagram with several events).
`new_decoder(options)`: with the `sensor` option (route `cot-in`, CoT straight from a sensor) the origin is the sensor's name and goes in front of
every uid, so two sensors that number their tracks alike never share a marker.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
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


def _affiliation_from_cot(cot_type: str) -> str:
    parts = cot_type.split("-")
    if len(parts) >= 2:
        code = parts[1].lower()
        if code in {"f", "h", "n", "u"}:
            return {
                "f": "friendly",
                "h": "hostile",
                "n": "neutral",
                "u": "unknown",
            }[code]
    return "unknown"


def _domain_from_cot(cot_type: str, default: str = DEFAULT_DOMAIN) -> str:
    parts = cot_type.split("-")
    if len(parts) >= 3:
        code = parts[2].upper()
        if code == "A":
            return "air"
        if code == "G":
            return "land"
        if code == "S":
            return "sea"
        if code == "P":
            return "space"
    return default


def _entity_from_cot(domain: str, cot_type: str, detail: dict[str, object]) -> str:
    cot_upper = cot_type.upper()
    if domain == "air":
        if "Q" in cot_upper or "UAV" in cot_upper or "UAV" in json.dumps(detail).upper():
            return "uav"
        return "aircraft"
    if domain == "land":
        if "-E-V" in cot_upper or "VEHICLE" in json.dumps(detail).upper():
            return "vehicle"
        if "-E-S" in cot_upper or "SENSOR" in json.dumps(detail).upper():
            return "sensor"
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
        if lat == 0.0 and lon == 0.0:
            return None                  # TAK's "no position": a client with no GPS fix reports 0,0, which is not a place
        if lat is not None and lon is not None:
            record["lat_deg"] = lat
            record["lon_deg"] = lon
            record["lat"] = lat
            record["lon"] = lon
        hae = _to_float(point.get("hae"))
        if hae is not None:
            record["alt_m"] = hae
        ce = _to_float(point.get("ce"))
        le = _to_float(point.get("le"))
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

    return record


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
