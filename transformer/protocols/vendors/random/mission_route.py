#!/usr/bin/env python3
"""GeoJSON/JSON mission routes and corridors on Zenoh -> route records."""

from __future__ import annotations

import hashlib
import json
import math
import time
from datetime import datetime, timezone





def _finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _epoch(text: str):
    """Epoch seconds of an ISO 8601 time; the text itself when it is not one."""
    try:
        parsed = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return text
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp()


def _geometry(value: dict) -> dict | None:
    if value.get("type") == "Feature":
        return value.get("geometry") if isinstance(value.get("geometry"), dict) else None
    return value if value.get("type") in ("LineString", "MultiLineString", "Polygon") else None


def normalize(value: dict, now: float | None = None) -> dict | None:
    if not isinstance(value, dict):
        return None
    geometry = _geometry(value)
    properties = value.get("properties") if isinstance(value.get("properties"), dict) else value
    if not geometry or not isinstance(properties, dict):
        return None
    if geometry.get("type") not in ("LineString", "MultiLineString", "Polygon"):
        return None
    coordinates = geometry.get("coordinates")
    if not isinstance(coordinates, list):
        return None
    try:
        shape = json.dumps(geometry, sort_keys=True, allow_nan=False)
    except ValueError:                                # a NaN or an endless number in the shape: nothing can draw it
        return None
    now = time.time() if now is None else float(now)
    # A route without an id is known by its shape: the time gave it a new marker every second
    uid = str(value.get("id") or properties.get("id") or properties.get("route_id")
              or "route-" + hashlib.sha256(shape.encode()).hexdigest()[:16])
    record = {"_ts": now, "_src": "mission_route", "uid": "ROUTE-" + uid[:140],
              "source_kind": "mission_route", "geometry": geometry,
              "route_type": str(properties.get("route_type") or properties.get("type") or "route")[:64],
              "route_properties": {str(k): v for k, v in list(properties.items())[:64]
                                   if isinstance(v, (str, bool, int)) or _finite(v)}}
    for target, keys in {"callsign": ("callsign", "name", "uas_id"),
                         "lower_altitude_m": ("lower_altitude_m", "min_alt_m"),
                         "upper_altitude_m": ("upper_altitude_m", "max_alt_m"),
                         "valid_from": ("valid_from", "start_time"),
                         "valid_until": ("valid_until", "end_time")}.items():
        for key in keys:
            item = properties.get(key)
            if target.startswith("valid_") and isinstance(item, str):
                item = _epoch(item)
            if isinstance(item, (str, int, float)):
                record[target] = item
                break
    # Use the first valid coordinate as a marker anchor for current output
    # layers; geometry-aware output will render the complete route.
    def first_point(value):
        if isinstance(value, list) and len(value) >= 2 and all(_finite(x) for x in value[:2]):
            return float(value[1]), float(value[0])
        if isinstance(value, list):
            for item in value:
                found = first_point(item)
                if found:
                    return found
        return None
    point = first_point(coordinates)
    if not point:
        return None
    record.update(lat_deg=point[0], lon_deg=point[1])
    flat_coordinates: list[float] = []
    for item in coordinates:
        if isinstance(item, list):
            stack = [item]
            while stack:
                value = stack.pop(0)
                if isinstance(value, list) and len(value) >= 2 and all(isinstance(x, (int, float)) for x in value[:2]):
                    if not all(_finite(x) for x in value[:2]):
                        return None                      # one point that is not a number makes the whole line unusable for whoever draws it
                    flat_coordinates.extend([float(value[0]), float(value[1])])
                elif isinstance(value, list):
                    stack[:0] = list(value)
    if flat_coordinates:
        record["coordinates"] = flat_coordinates
    record["properties_json"] = json.dumps(record["route_properties"], separators=(",", ":"))
    return record


def decode(data: bytes, origin: str = "") -> list[tuple[dict, dict]]:
    """Bytes (one JSON object or a list of them) -> [(record, hints)]. No keys, no session: the route file beside this protocol decides where the result goes."""
    try:
        value = json.loads(data.decode("utf-8"))
    except ValueError:
        return []
    records = (normalize(item) for item in (value if isinstance(value, list) else [value]))
    return [(record, {}) for record in records if record]
