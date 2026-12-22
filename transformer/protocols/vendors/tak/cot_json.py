#!/usr/bin/env python3
"""CoT in a JSON envelope (a partner's "tak_cot" messages) -> normalized tracks. Pure: no Zenoh, sockets, keys, roots, env or state paths.

The envelope (seen on a real feed) carries an ordinary CoT XML event as text:

    {"kind": "tak_cot", "site_id": "...", "sequence": 40091, "timestamp": "<ISO 8601>", "cot_uid": "...", "cot_type": "a-u-A-M-F-Q",
     "cot_xml": "<event ...>...</event>", "synthetic": true}

`cot_xml` goes through the same reader as any CoT (`cot.decode`: atoms with a real position only, no DTDs, our own export dropped), so the JSON adds
nothing to decide. `synthetic: true` is kept as `simulated: true` on the track (the partner marks such tracks as simulated; a C2 or release rule can
hold them back). Anything that is not this envelope is not a track.

`sniff(data, key, route)` says whether a payload is such an envelope, so the relay can start the route for a peer that sends it.
"""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET

from protocols.vendors.random.identity import XML_FORBIDDEN
from protocols.vendors.tak import cot

_MAX_BYTES = 256 * 1024
KIND = "tak_cot"


def _envelope(data: bytes) -> dict | None:
    if len(data) > _MAX_BYTES or data.lstrip()[:1] != b"{":
        return None
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if isinstance(doc, dict) and doc.get("kind") == KIND and isinstance(doc.get("cot_xml"), str):
        return doc
    return None


def decode(data: bytes, origin: str = "") -> list:
    """[(record, hints)] for one envelope; [] when it is not one or holds no track."""
    doc = _envelope(data)
    if doc is None:
        return []
    out = cot.decode(XML_FORBIDDEN.sub("", doc["cot_xml"]).encode("utf-8"), origin or "cot-json")
    for record, _ in out:
        record["_ingress"] = "cot-json"
        if doc.get("synthetic") is True:
            record["simulated"] = True
    return out


def sniff(data: bytes, key: str = "", route: dict | None = None) -> bytes | None:
    """The bytes when `data` is a "tak_cot" envelope, else None."""
    return data if _envelope(data) is not None else None


def envelope(xml: str, site_id: str, sequence: int, timestamp: str, synthetic: bool = False) -> bytes | None:
    """The encoder: one CoT event as the "tak_cot" envelope (uid and type read from the event itself), or None when the XML is not an event.
    `synthetic` marks a simulated or test track for the receiver. A character XML cannot carry is dropped, never the event."""
    xml = XML_FORBIDDEN.sub("", xml)
    try:
        event = ET.fromstring(xml)
    except ET.ParseError:
        return None
    if event.tag != "event" or not event.get("uid"):
        return None
    return json.dumps({"kind": KIND, "site_id": site_id, "sequence": sequence, "timestamp": timestamp, "cot_uid": event.get("uid"),
                       "cot_type": event.get("type", ""), "cot_xml": xml, "synthetic": bool(synthetic)}, separators=(",", ":")).encode("utf-8")
