#!/usr/bin/env python3
"""Embedded GeoJSON Point -> normalized tracks.

Same raw topic as protocols/vendors/random/generic_json.py
(<root>/raw/ingest/<key>), a different recognition strategy: some
participants bury a standard GeoJSON Point Feature — {"type": "Feature",
"geometry": {"type": "Point", "coordinates": [lon, lat, ...]}} — arbitrarily
deep inside their own proprietary wrapper object rather than publishing
flat lat/lon fields. generic_json.py's flat/one-level-nested lookup never
finds that; this file walks the whole payload looking for the GeoJSON shape
specifically, regardless of what it's nested under.

Bounded recursion (depth and node count) — payload shape is untrusted trial-
fabric input, not sized or structured by us.
"""

from __future__ import annotations

import json
import time


_MAX_DEPTH = 8
_MAX_NODES = 2000


def _find_point_feature(node, depth: int, budget: list[int]):
    """Return (lon, lat, altitude or None) from the first GeoJSON Point Feature found, or None."""
    if depth > _MAX_DEPTH or budget[0] <= 0:
        return None
    budget[0] -= 1

    if isinstance(node, dict):
        geometry = node.get("geometry")
        if (
            node.get("type") == "Feature"
            and isinstance(geometry, dict)
            and geometry.get("type") == "Point"
        ):
            coords = geometry.get("coordinates")
            if isinstance(coords, list) and len(coords) >= 2:
                try:
                    lon, lat = float(coords[0]), float(coords[1])
                except (TypeError, ValueError):
                    lon = lat = None
                if lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
                    alt = None                      # RFC 7946: the third coordinate is the altitude in metres (the encoder below writes `geo_alt_m` there)
                    if len(coords) >= 3 and isinstance(coords[2], (int, float)) and not isinstance(coords[2], bool) and abs(coords[2]) < 1e6:
                        alt = float(coords[2])
                    return lon, lat, alt
        for value in node.values():
            found = _find_point_feature(value, depth + 1, budget)
            if found is not None:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _find_point_feature(item, depth + 1, budget)
            if found is not None:
                return found
    return None


def to_feature(track: dict) -> dict | None:
    """The reverse of `normalize`: a GeoJSON Point Feature ([lon, lat, altitude]) carrying the track id as `_id`. None without a usable position."""
    try:
        lat, lon = float(track["lat_deg"]), float(track["lon_deg"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    coordinates = [lon, lat] + ([float(track["geo_alt_m"])] if track.get("geo_alt_m") is not None else [])
    feature: dict = {"type": "Feature", "_id": str(track.get("uid") or track.get("callsign") or "unknown"), "geometry": {"type": "Point", "coordinates": coordinates}}
    properties = {k: track[k] for k in ("callsign", "speed_ms", "heading_deg", "affiliation") if isinstance(track.get(k), (str, int, float))}
    if properties:
        feature["properties"] = properties
    return feature


def normalize(payload, origin: str) -> dict | None:
    found = _find_point_feature(payload, 0, [_MAX_NODES])
    if found is None:
        return None
    lon, lat, alt = found
    # `_id` is what this module's own encoder writes; a feed of standard GeoJSON carries `id` (RFC 7946 section 3.2). Without it every Feature of one
    # origin got the same uid and became one marker.
    raw_id = (payload.get("_id") or payload.get("id")) if isinstance(payload, dict) else None
    record = {
        "_ts": time.time(),
        "_src": "ingest:geojson:" + origin,
        "derived": "geojson",                   # translated from a feed that is already a common format, not from the native data
        "uid": "INGEST-" + "".join(
            ch if ch.isalnum() or ch in "._:-" else "_" for ch in str(raw_id or origin))[:120],
        "lat_deg": round(lat, 6),
        "lon_deg": round(lon, 6),
        "callsign": str(raw_id or origin)[:120],
    }
    if alt is not None:
        record["geo_alt_m"] = round(alt, 2)
    return record


def decode(data: bytes, origin: str) -> list[tuple[dict, dict]]:
    """Bytes -> [(record, hints)]. No keys, no session: the route file beside this protocol decides where the result goes."""
    try:
        payload = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return []                       # not JSON: not addressed to this protocol
    record = normalize(payload, origin)
    return [(record, {})] if record else []


encode = to_feature        # the encoder of this protocol sits in the same file
