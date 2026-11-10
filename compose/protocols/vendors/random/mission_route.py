#!/usr/bin/env python3
"""GeoJSON/JSON mission routes and corridors on Zenoh -> route records."""

from __future__ import annotations

import json
import time





def _geometry(value: dict) -> dict | None:
    if value.get("type") == "Feature":
        return value.get("geometry") if isinstance(value.get("geometry"), dict) else None
    return value if value.get("type") in {"LineString", "MultiLineString", "Polygon"} else None


def normalize(value: dict, now: float | None = None) -> dict | None:
    if not isinstance(value, dict):
        return None
    geometry = _geometry(value)
    properties = value.get("properties") if isinstance(value.get("properties"), dict) else value
    if not geometry or not isinstance(properties, dict):
        return None
    if geometry.get("type") not in {"LineString", "MultiLineString", "Polygon"}:
        return None
    coordinates = geometry.get("coordinates")
    if not isinstance(coordinates, list):
        return None
    now = time.time() if now is None else float(now)
    uid = str(value.get("id") or properties.get("id") or properties.get("route_id") or "route-" + str(int(now)))
    record = {"_ts": now, "_src": "mission_route", "uid": "ROUTE-" + uid[:140],
              "source_kind": "mission_route", "geometry": geometry,
              "route_type": str(properties.get("route_type") or properties.get("type") or "route")[:64],
              "route_properties": {str(k): v for k, v in list(properties.items())[:64]
                                   if isinstance(v, (str, int, float, bool))}}
    for target, keys in {"callsign": ("callsign", "name", "uas_id"),
                         "lower_altitude_m": ("lower_altitude_m", "min_alt_m"),
                         "upper_altitude_m": ("upper_altitude_m", "max_alt_m"),
                         "valid_from": ("valid_from", "start_time"),
                         "valid_until": ("valid_until", "end_time")}.items():
        for key in keys:
            item = properties.get(key)
            if isinstance(item, (str, int, float)):
                record[target] = item
                break
    # Use the first valid coordinate as a marker anchor for current output
    # layers; geometry-aware output will render the complete route.
    def first_point(value):
        if isinstance(value, list) and len(value) >= 2 and all(isinstance(x, (int, float)) for x in value[:2]):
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
                    flat_coordinates.extend([float(value[0]), float(value[1])])
                elif isinstance(value, list):
                    stack[:0] = list(value)
    if flat_coordinates:
        record["coordinates"] = flat_coordinates
    record["properties_json"] = json.dumps(record["route_properties"], separators=(",", ":"))
    return record


def decode(data: bytes, origin: str = "") -> list[tuple[dict, dict]]:
    """Bytes (one JSON object or a list of them) -> [(record, hints)]. No keys, no session: the route file beside this protocol decides where the result goes."""
    value = json.loads(data.decode("utf-8"))
    records = (normalize(item) for item in (value if isinstance(value, list) else [value]))
    return [(record, {}) for record in records if record]
