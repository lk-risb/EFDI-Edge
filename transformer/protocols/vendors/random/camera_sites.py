#!/usr/bin/env python3
"""Camera detection feeds -> static sensor-site markers.

Some trial-fabric participants publish camera-based detections under
"<org>/<camera-name>/detections_<site>/v1" (confirmed live: "hawk01",
sites "heathrow" and "berlin"). The payload carries per-frame detection
counts and an embedded JPEG keyframe, but no coordinates at all — cameras
are fixed, so unlike every other normalizer here (which reads a position
out of the payload), this one reads it out of a small known-sites table
keyed by the site name already encoded in the topic itself.

Deliberately narrow: only sites in _KNOWN_SITES are placed. A camera name
this pod hasn't seen before publishes nothing rather than guessing a
location — add it to the table once its real site is confirmed, the same
as any other vendor-specific mapping in this codebase.

Reuses tak_layer.py's existing sensor-alert coloring (green/yellow/red by
last_detection_ts age, see layers/vendors/tak/tak_layer.py's _sensor_alert_cot_type)
instead of adding a new remarks branch there: this file only sets
last_detection_ts when the frame actually reports a detection, exactly the
same signal dronuradaras_bridge.py already produces for the same color
logic. No tak_layer.py changes needed to show this.
"""

from __future__ import annotations

import json
import re
import time

from protocols.vendors.random import finite


# (lat, lon) — approximate site coordinates, not the camera's exact mount
# point (not published, and not needed at this zoom level).
_KNOWN_SITES = {
    "heathrow": (51.4700, -0.4543),   # London Heathrow Airport
    "berlin": (52.3667, 13.5033),     # Berlin Brandenburg Airport (BER)
}

_TOPIC_RE = re.compile(r"/([^/]+)/detections_([a-z0-9_-]+)/v\d+$", re.IGNORECASE)


def normalize(payload: dict, key: str) -> dict | None:
    match = _TOPIC_RE.search(key)
    if not match:
        return None
    camera, site = match.group(1), match.group(2).lower()
    coords = _KNOWN_SITES.get(site)
    if coords is None:
        return None
    if not isinstance(payload, dict):
        return None
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    num_detections = finite.number(data.get("num_detections"))
    lat, lon = coords

    record = {
        "_ts": time.time(),
        "_src": "ingest:camera:" + camera,
        "derived": "camera-sites",              # built from a site list, not from native sensor data
        "sensor_type": "camera",
        "sensor_id": "INGEST-{}-{}".format(camera, site),
        "sensor_name": "{} ({})".format(camera, site),
        "lat_deg": lat,
        "lon_deg": lon,
        "is_online": True,
    }
    if num_detections and num_detections > 0:
        record["last_detection_ts"] = time.time()
        record["detection_count"] = int(num_detections)
    return record


def decode(data: bytes, origin: str) -> list[tuple[dict, dict]]:
    """Bytes -> [(record, hints)]; origin is the key the message came on (it names the site). No keys, no session: the route file beside this protocol decides where the result goes."""
    try:
        payload = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return []                       # not JSON: not addressed to this protocol
    record = normalize(payload, origin)
    return [(record, {})] if record else []
