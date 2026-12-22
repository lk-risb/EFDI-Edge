#!/usr/bin/env python3
"""Generic MQTT sensor JSON on Zenoh -> normalized sensor records.

bridges/vendors/random/mqtt_bridge.py lands raw broker payloads under ``.../raw/mqtt/**``.
MQTT carries no schema of its own, so this translator accepts a deliberately
small, documented contract and ignores anything that does not match:

  required : an identifier  (id | uid | sensor_id | device_id | name)
             a latitude     (lat | latitude | lat_deg)
             a longitude    (lon | lng | longitude | lon_deg)
  optional : time (ts | time | timestamp, epoch seconds or ISO-8601)
             alt | altitude | alt_m, speed | speed_ms, heading | course,
             type | sensor_type, label | name

A payload missing a position is not a map object and is skipped — its exact
bytes remain on the raw topic for a vendor-specific normalizer to handle.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone

from protocols.vendors.random.radar_privacy import looks_like_sensor

_ID_KEYS = ("id", "uid", "sensor_id", "device_id", "serial", "name")
_LAT_KEYS = ("lat", "latitude", "lat_deg")
_LON_KEYS = ("lon", "lng", "longitude", "lon_deg")
_TIME_KEYS = ("ts", "time", "timestamp", "observed_at")


def _first(payload: dict, keys) -> object:
    for key in keys:
        if key in payload and payload[key] is not None:
            return payload[key]
    return None


def _number(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _epoch(value, now: float) -> float:
    number = _number(value)
    if number is not None:
        # Milliseconds are as common as seconds on IoT brokers.
        return number / 1000.0 if number > 1e11 else number
    if isinstance(value, str):
        try:
            text = value.strip().replace("Z", "+00:00")
            parsed = datetime.fromisoformat(text)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.timestamp()
        except ValueError:
            return now
    return now


def to_payload(track: dict) -> dict | None:
    """The reverse of `normalize`: a flat JSON payload in the first vocabulary it reads (id, lat, lon, ts in seconds, alt, speed, heading, type, label). None
    without a usable position."""
    try:
        lat, lon = float(track["lat_deg"]), float(track["lon_deg"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    payload: dict = {"id": str(track.get("uid") or track.get("callsign") or "unknown"), "lat": lat, "lon": lon, "ts": float(track.get("_ts") or time.time())}
    for key, source in (("alt", "geo_alt_m"), ("speed", "speed_ms"), ("heading", "heading_deg")):
        if track.get(source) is not None:
            payload[key] = float(track[source])
    for key, source in (("type", "sensor_type"), ("label", "label")):
        if track.get(source):
            payload[key] = str(track[source])
    return payload


def normalize(payload: dict, mqtt_topic: str = "", now: float | None = None) -> dict | None:
    """Map one vendor payload onto the fabric contract, or None if it cannot be."""
    if not isinstance(payload, dict):
        return None
    lat = _number(_first(payload, _LAT_KEYS))
    lon = _number(_first(payload, _LON_KEYS))
    if lat is None or lon is None or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        return None
    raw_id = _first(payload, _ID_KEYS)
    if raw_id is None:
        return None
    now = time.time() if now is None else float(now)

    record = {
        "_ts": _epoch(_first(payload, _TIME_KEYS), now),
        "_src": "mqtt",
        # behind its topic: every vendor has a device 1
        "uid": "MQTT-" + "".join(ch if ch.isalnum() or ch in "._:-" else "_" for ch in (mqtt_topic[-80:] + ":" if mqtt_topic else "") + str(raw_id)[:120]),
        "lat_deg": round(lat, 7),
        "lon_deg": round(lon, 7),
        "source_kind": "mqtt_sensor",
    }
    if mqtt_topic:
        record["mqtt_topic"] = mqtt_topic

    for target, keys in (("geo_alt_m", ("alt", "altitude", "alt_m", "geo_alt_m")),
                         ("speed_ms", ("speed", "speed_ms")),
                         ("heading_deg", ("heading", "course", "heading_deg"))):
        value = _number(_first(payload, keys))
        if value is not None:
            record[target] = value

    for target, keys in (("sensor_type", ("type", "sensor_type")),
                         ("label", ("label", "name"))):
        value = _first(payload, keys)
        if isinstance(value, (str, int, float)):
            record[target] = str(value)[:120]

    extras = {str(k): v for k, v in list(payload.items())[:64]
              if isinstance(v, (str, int, float, bool))}
    record["properties_json"] = json.dumps(extras, separators=(",", ":"))
    return record


def decode(data: bytes, origin: str = "") -> list[tuple[dict, dict]]:
    """Bytes -> [(record, hints)]; origin is the MQTT topic the message came on. No keys, no session: the route file beside this protocol decides where the result goes."""
    try:
        payload = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return []                       # not JSON: not addressed to this protocol
    record = normalize(payload, origin)
    if not record:
        return []
    device = payload.get("device") if isinstance(payload, dict) else None
    # a record that says it is a sensor is that sensor's own position: the translator's sensor_privacy transform keeps it off C2 unless the operator lists the source; a record that does not is a target and passes
    says_sensor = looks_like_sensor(record.get("sensor_type"), record.get("label"), payload.get("kind"), payload.get("role"), payload.get("entity"),
                                    device.get("type") if isinstance(device, dict) else None)
    return [(record, {"privacy": "site"} if says_sensor else {})]


encode = to_payload        # the encoder of this protocol sits in the same file
