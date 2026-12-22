#!/usr/bin/env python3
"""Common sensor-health JSON translator on Zenoh."""

from __future__ import annotations

import json
import time





def normalize(value: dict, now: float | None = None, origin: str = "") -> dict | None:
    if not isinstance(value, dict):
        return None
    payload = value
    sensor_id = payload.get("sensor_id") or payload.get("sensor") or payload.get("node_id") or payload.get("id")
    if sensor_id is None:
        return None
    now = time.time() if now is None else float(now)
    status = str(value.get("status") or value.get("state") or "unknown").lower()[:64]
    record = {"_ts": now, "_src": "sensor_health", "uid": "HEALTH-{}{}".format(origin[-80:] + ":" if origin else "", str(sensor_id)[:120]),
              "sensor_id": str(sensor_id)[:160], "health_status": status,
              "status": status,
              "source_kind": "sensor_health"}
    for output, keys in {
        "lat_deg": ("lat_deg", "latitude", "lat"),
        "lon_deg": ("lon_deg", "longitude", "lon"),
        "alt_m": ("alt_m", "altitude_m", "altitude"),
        "last_detection_ts": ("last_detection_ts", "last_detection_timestamp"),
    }.items():
        for key in keys:
            item = payload.get(key)
            if isinstance(item, (int, float)) and not isinstance(item, bool):
                record[output] = float(item)
                break
    for output, keys in {"model": ("model", "model_name"), "firmware": ("firmware", "version"),
                         "health_detail": ("detail", "message", "reason")}.items():
        for key in keys:
            item = payload.get(key)
            if isinstance(item, (str, int, float)):
                record[output] = str(item)[:512]
                break
    if "last_detection_ts" in record:
        record["last_detection_timestamp"] = record["last_detection_ts"]
    if "health_detail" in record:
        record["detail"] = record["health_detail"]
    return record


def decode(data: bytes, origin: str = "") -> list[tuple[dict, dict]]:
    """Bytes (one JSON object or a list of them) -> [(record, hints)]. No keys, no session: the route file beside this protocol decides where the result goes."""
    try:
        value = json.loads(data.decode("utf-8"))
    except ValueError:
        return []
    records = (normalize(item, origin=origin) for item in (value if isinstance(value, list) else [value]))
    # `health`: the record is about the sensor itself, so its position is the sensor's site (hidden unless the operator lists the source)
    return [(record, {"privacy": "health"}) for record in records if record]
