#!/usr/bin/env python3
"""OASIS CAP 1.2 XML on Zenoh -> normalized alert/area records.

Input publishers (weather, NOTAM, civil protection, UTM) publish complete CAP
documents under ``.../raw/cap/**``.  This translator owns no HTTP endpoint and
publishes JSON understood by the CoT/NVG layers.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import time

from defusedxml import ElementTree as ET


MAX_XML = 2_000_000
_NS = "urn:oasis:names:tc:emergency:cap:1.2"


def _text(parent, name: str) -> str:
    if parent is None:
        return ""
    for child in list(parent):
        if child.tag.split("}")[-1] == name and child.text:
            return " ".join(child.text.split())
    found = parent.find(".//{%s}%s" % (_NS, name))
    if found is not None and found.text:
        return " ".join(found.text.split())
    return ""


def _timestamp(value: str) -> float | None:
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.timestamp()
    except ValueError:
        return None


def _point(value: str) -> tuple[float, float] | None:
    parts = [p.strip() for p in value.split(",")]
    if len(parts) < 2:
        return None
    try:
        lat, lon = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon


def _geometry(area) -> tuple[dict | None, tuple[float, float] | None]:
    polygons: list[list[list[float]]] = []
    circles: list[dict] = []
    for child in area.iter():
        local = child.tag.split("}")[-1]
        text = (child.text or "").strip()
        if local == "polygon" and text:
            points = [_point(p) for p in text.split(" ")]
            points = [p for p in points if p]
            if len(points) >= 3:
                ring = [[lon, lat] for lat, lon in points]
                if ring[0] != ring[-1]:
                    ring.append(ring[0])
                polygons.append(ring)
        elif local == "circle" and text:
            parts = text.split()
            point = _point(parts[0]) if parts else None
            try:
                radius_km = float(parts[1]) if len(parts) > 1 else 0.0
            except ValueError:
                radius_km = 0.0
            if point and math.isfinite(radius_km) and radius_km > 0:
                circles.append({"type": "Circle", "center": [point[1], point[0]],
                                "radius_km": min(radius_km, 1000.0)})
    if polygons:
        ring = polygons[0]
        lat = sum(point[1] for point in ring[:-1]) / max(1, len(ring) - 1)
        lon = sum(point[0] for point in ring[:-1]) / max(1, len(ring) - 1)
        geometry = {"type": "Polygon", "coordinates": [ring]}
        return geometry, (lat, lon)
    if circles:
        circle = circles[0]
        lon, lat = circle["center"]
        return circle, (lat, lon)
    description = _text(area, "areaDesc")
    match = re.search(r"(-?\d+(?:\.\d+)?)[, ]+(-?\d+(?:\.\d+)?)", description)
    point = _point(match.group(0).replace(" ", ",")) if match else None
    return None, point


def parse_cap(xml: bytes, now: float | None = None) -> list[dict]:
    if len(xml) > MAX_XML:
        return []
    try:
        root = ET.fromstring(xml)
    except (ET.ParseError, ValueError):
        return []
    now = time.time() if now is None else float(now)
    identifier = _text(root, "identifier") or "cap-" + str(int(now))
    status = (_text(root, "status") or "actual").lower()
    sent = _timestamp(_text(root, "sent")) or now
    records: list[dict] = []
    infos = [element for element in root.iter()
             if element.tag.split("}")[-1] == "info"]
    for index, info in enumerate(infos):
        event = _text(info, "event")
        severity = (_text(info, "severity") or "unknown").lower()
        urgency = (_text(info, "urgency") or "unknown").lower()
        certainty = (_text(info, "certainty") or "unknown").lower()
        effective = _timestamp(_text(info, "effective")) or sent
        expires = _timestamp(_text(info, "expires"))
        for area_index, area in enumerate(
                element for element in info.iter()
                if element.tag.split("}")[-1] == "area"):
            geometry, point = _geometry(area)
            if not point:
                continue
            uid = "CAP-{}-{}".format(identifier, index * 100 + area_index)
            record = {
                "_ts": now,
                "_src": "cap",
                "uid": uid[:160],
                "lat_deg": round(point[0], 7),
                "lon_deg": round(point[1], 7),
                "source_kind": "cap_alert",
                "cap_identifier": identifier[:160],
                "cap_status": status,
                "cap_event": event[:256],
                "cap_severity": severity,
                "cap_urgency": urgency,
                "cap_certainty": certainty,
                "cap_headline": _text(info, "headline")[:512],
                "cap_description": _text(info, "description")[:1024],
                "cap_sent": sent,
                "cap_effective": effective,
                "cap_expires": expires,
                "cap_active": effective <= now and (expires is None or now <= expires),
            }
            if geometry:
                record["geometry"] = geometry
                if geometry.get("type") == "Circle":
                    record["radius_km"] = geometry["radius_km"]
                record["geometry_json"] = json.dumps(geometry, separators=(",", ":"))
            record["identifier"] = record["cap_identifier"]
            record["status"] = record["cap_status"]
            record["severity"] = record["cap_severity"]
            record["event"] = record["cap_event"]
            record["headline"] = record["cap_headline"]
            record["description"] = record["cap_description"]
            record["effective"] = record["cap_effective"]
            if expires is not None:
                record["expires"] = expires
            records.append(record)
    return records


def build_cap(records: list[dict], sender: str = "efdi", now: float | None = None) -> list[bytes]:
    """CAP 1.2 documents, the reverse of `parse_cap`: the records are grouped by `cap_identifier` into one <alert> document each (parse_cap reads one alert per
    document, so each is its own bytes), one <info> with one <area> per record. Keys: cap_identifier, cap_status, cap_event, cap_severity,
    cap_urgency, cap_certainty, cap_headline, cap_description, cap_sent / cap_effective / cap_expires (epoch seconds), geometry (Polygon or Circle as parse_cap
    makes it) or lat_deg/lon_deg (written in the area description). A record with no position is left out; the list is empty when none is left."""
    import xml.etree.ElementTree as StdET

    def iso(epoch: float) -> str:
        return dt.datetime.fromtimestamp(float(epoch), tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")

    now = time.time() if now is None else float(now)
    StdET.register_namespace("", _NS)
    groups: dict[str, list[dict]] = {}
    for record in records:
        if record.get("lat_deg") is None or record.get("lon_deg") is None:
            continue
        groups.setdefault(str(record.get("cap_identifier") or record.get("identifier") or "cap-" + str(int(now))), []).append(record)
    alerts = []
    for identifier, group in groups.items():
        first = group[0]
        alert = StdET.Element("{%s}alert" % _NS)
        for name, value in (("identifier", identifier), ("sender", sender), ("sent", iso(first.get("cap_sent") or now)),
                            ("status", (first.get("cap_status") or "actual").capitalize()), ("msgType", "Alert"), ("scope", "Public")):
            StdET.SubElement(alert, "{%s}%s" % (_NS, name)).text = str(value)
        for record in group:
            info = StdET.SubElement(alert, "{%s}info" % _NS)
            for name, value in (("category", "Met"), ("event", record.get("cap_event") or "event"), ("urgency", (record.get("cap_urgency") or "unknown").capitalize()),
                                ("severity", (record.get("cap_severity") or "unknown").capitalize()), ("certainty", (record.get("cap_certainty") or "unknown").capitalize()),
                                ("effective", iso(record.get("cap_effective") or first.get("cap_sent") or now))):
                StdET.SubElement(info, "{%s}%s" % (_NS, name)).text = str(value)
            if record.get("cap_expires") is not None:
                StdET.SubElement(info, "{%s}expires" % _NS).text = iso(record["cap_expires"])
            for name, key in (("headline", "cap_headline"), ("description", "cap_description")):
                if record.get(key):
                    StdET.SubElement(info, "{%s}%s" % (_NS, name)).text = str(record[key])
            area = StdET.SubElement(info, "{%s}area" % _NS)
            geometry = record.get("geometry") or {}
            StdET.SubElement(area, "{%s}areaDesc" % _NS).text = "{:.6f},{:.6f}".format(record["lat_deg"], record["lon_deg"])
            if geometry.get("type") == "Polygon":
                ring = geometry["coordinates"][0]
                StdET.SubElement(area, "{%s}polygon" % _NS).text = " ".join("{:.6f},{:.6f}".format(lat, lon) for lon, lat in ring)
            elif geometry.get("type") == "Circle":
                lon, lat = geometry["center"]
                StdET.SubElement(area, "{%s}circle" % _NS).text = "{:.6f},{:.6f} {}".format(lat, lon, geometry["radius_km"])
        alerts.append(alert)
    return [StdET.tostring(alert, encoding="utf-8") for alert in alerts]


def decode(data: bytes, origin: str = "") -> list[tuple[dict, dict]]:
    """CAP 1.2 XML -> [(record, hints)]. No keys, no session: the route file beside this protocol decides where the result goes (and whether inactive alerts pass)."""
    return [(record, {}) for record in parse_cap(data)]


encode = build_cap         # the encoder of this protocol sits in the same file


_CAP_ROOT = re.compile(rb"^\s*(?:\xef\xbb\xbf)?\s*(?:<\?xml[^>]*\?>\s*)?<(?:[A-Za-z_][\w.-]*:)?alert[\s>]", re.S)


def sniff(data: bytes, key: str = "", route: dict | None = None) -> bytes | None:
    """The bytes as this protocol's route reads them when `data` is a CAP alert (root element alert in the OASIS CAP namespace), else None."""
    head = data[:2048]
    return data if _CAP_ROOT.match(head) and b"emergency:cap" in head else None
