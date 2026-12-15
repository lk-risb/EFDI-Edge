#!/usr/bin/env python3
"""Generic flat/nested JSON with a position -> normalized tracks.

bridges/vendors/random/the federation and edge bridges lands anything it can't identify as ASTERIX under
<root>/raw/ingest/<key>, unmodified — a trial fabric has no shared
schema, so this translator accepts a deliberately small, documented contract
and ignores anything that does not match, same approach as
protocols/vendors/random/mqtt_json.py for MQTT's equally schema-less broker traffic:

  required : a latitude/longitude, either a flat key pair (lat|latitude|
             lat_deg / lon|lng|longitude|lon_deg) or nested one level under
             "location" (covers the "catalyst" convention several trial-
             fabric participants use: {"location": {"latitude", "longitude"}})
  optional : id (ci_uuid|ci_name|id|uid), affiliation (top-level
             "affiliation", or nested "metadata.affiliation"), dimension
             (top-level "dimension": air|land|sea|space, else guessed from
             a "type"/"device.type" string containing uav/aircraft/vessel/
             ship, else "land"), label (ci_name|label|name)

A batch is also accepted: one message {"tracks": [ {id, lat, lon, ...}, ... ]} (a radar cycle). Each element becomes its own track; the message's
"system", "site", "sensor" and "simulated" are carried onto it, and its id is "<system>/<site>/<id>" so two sensors' ids never collide. An element with an
altitude of 1000 m or more and a "doppler_mps" (a radar return, no dimension stated) is drawn as air; ask the sender for an explicit "dimension".
A simulated batch ("simulated": true) is labelled "SIM <id>" and carries simulated=True, so nobody mistakes it for a real aircraft.

A payload missing a position is not a map object and is skipped — its exact
bytes remain on the raw topic for protocols/vendors/random/geojson.py or a future
normalizer to try.
"""

from __future__ import annotations

import json
import re
import time

from protocols.vendors.random.airframe import names_airframe

_LAT_KEYS = ("lat", "latitude", "lat_deg")
_LON_KEYS = ("lon", "lng", "longitude", "lon_deg")
_ID_KEYS = ("ci_uuid", "ci_name", "id", "uid", "drone")
_LABEL_KEYS = ("ci_name", "label", "name", "drone")
_AFFILIATION_SLOT = {
    "friendly": "friendly",
    "hostile": "hostile",
    "neutral": "neutral",
}
_DIMENSIONS = ("air", "land", "sea", "space")
# A participant that sends ADS-B names the object by its bare 6-digit ICAO address and
# declares no dimension or type; without this it is drawn as a stationary ground unit.
_ICAO_HEX = re.compile(r"^(?:[A-Za-z]+:)?([0-9a-fA-F]{6})$")   # bare, or behind a word prefix ("STATES:502D5A")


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


def _position(payload: dict) -> tuple[float, float] | None:
    lat = _number(_first(payload, _LAT_KEYS))
    lon = _number(_first(payload, _LON_KEYS))
    if lat is None or lon is None:
        location = payload.get("location")
        if isinstance(location, dict):
            lat = _number(_first(location, ("latitude",) + _LAT_KEYS))
            lon = _number(_first(location, ("longitude",) + _LON_KEYS))
    if lat is None or lon is None or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        return None
    return lat, lon


def _cot_type(payload: dict) -> str:
    """The CoT type the source itself states at the top level (goat.geo.track)."""
    return str(payload.get("cot_type") or "")


def _dimension(payload: dict) -> str:
    cot = _cot_type(payload)
    if cot.startswith("a-") and cot.count("-") >= 2 and cot.split("-")[2] in ("A", "S", "G", "P"):
        return {"A": "air", "S": "sea", "G": "land", "P": "space"}[cot.split("-")[2]]
    explicit = str(payload.get("dimension", "")).lower()
    if explicit in _DIMENSIONS:
        return explicit
    kind = " ".join(str(v) for v in (
        payload.get("type"), (payload.get("device") or {}).get("type"),
    ) if v).lower()
    if "uav" in kind or "aircraft" in kind or "drone" in kind:
        return "air"
    if "vessel" in kind or "ship" in kind or "boat" in kind:
        return "sea"
    if names_airframe(*(payload.get(k) for k in _ID_KEYS + _LABEL_KEYS)):
        return "air"
    return "land"


def _affiliation_slot(payload: dict) -> str:
    raw = str(payload.get("affiliation")
              or (payload.get("metadata") or {}).get("affiliation", "")).lower()
    return _AFFILIATION_SLOT.get({"friend": "friendly"}.get(raw, raw), "unknown")


def to_payload(track: dict) -> dict | None:
    """A flat JSON payload `normalize` recognises, from a normalized track (the reverse direction): id, lat, lon, label, dimension, affiliation, type, cot_type,
    and the numeric fields it passes on. None without a usable position."""
    try:
        lat, lon = float(track["lat_deg"]), float(track["lon_deg"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    payload: dict = {"id": str(track.get("uid") or track.get("callsign") or "unknown"), "lat": lat, "lon": lon}
    if track.get("callsign"):
        payload["label"] = str(track["callsign"])
    for key, source in (("dimension", "dimension"), ("affiliation", "affiliation"), ("type", "target_type"), ("cot_type", "cot_type")):
        if track.get(source):
            payload[key] = str(track[source])
    for key in ("geo_alt_m", "speed_ms", "heading_deg"):
        if track.get(key) is not None:
            payload[key] = float(track[key])
    return payload


def expand_batch(payload) -> list[dict]:
    """The single-track payloads inside a {"tracks": [...]} batch (empty when it is not one). Context fields of the batch are copied onto each element."""
    if not isinstance(payload, dict) or _position(payload) is not None:
        return []
    items = payload.get("tracks")
    if not isinstance(items, list):
        return []
    context = {k: payload[k] for k in ("system", "site", "sensor", "simulated", "affiliation", "dimension") if k in payload}
    out = []
    for item in items[:5000]:
        if not isinstance(item, dict) or item.get("id") is None:
            continue
        element = {**context, **item}
        element["id"] = "/".join(str(v) for v in (context.get("system"), context.get("site"), item["id"]) if v)
        if "dimension" not in element and not element.get("type"):
            altitude = _number(item.get("alt_m"))
            if altitude is not None and altitude >= 1000 and "doppler_mps" in item:
                element["dimension"] = "air"
        if payload.get("simulated") is True:
            element["name"] = "SIM {}".format(item["id"])
        out.append(element)
    return out


def normalize(payload: dict, origin: str) -> dict | None:
    """Map one participant's payload onto the fabric contract, or None if it cannot be."""
    if not isinstance(payload, dict):
        return None
    position = _position(payload)
    if position is None:
        return None
    lat, lon = position
    raw_id = _first(payload, _ID_KEYS) or origin
    label = _first(payload, _LABEL_KEYS)

    record = {
        "_ts": time.time(),
        "_src": "ingest:json:" + origin,
        "derived": "json",                      # translated from a feed that is already a common format, not from the native data
        "uid": "INGEST-" + "".join(
            ch if ch.isalnum() or ch in "._:-" else "_" for ch in str(raw_id))[:120],
        "lat_deg": round(lat, 6),
        "lon_deg": round(lon, 6),
        "callsign": str(label)[:120] if label else str(raw_id)[:120],
    }
    altitude = _number(payload.get("alt_m"))
    if altitude is not None:
        record["alt_m"] = altitude
    if payload.get("simulated") is True:
        record["simulated"] = True
    dimension = _dimension(payload)
    icao = _ICAO_HEX.match(str(raw_id)) or _ICAO_HEX.match(record["callsign"])
    if dimension == "land" and not payload.get("dimension") and not payload.get("type") and icao:
        # Key it by icao24 like every other ADS-B source, so it merges with the same aircraft
        # from dangausakis or any other feed, and draw it as an aircraft.
        record["icao24"] = icao.group(1).lower()
        record["target_type"] = "aircraft"
        dimension = "air"
    elif dimension == "air" and (
            _cot_type(payload).endswith("-Q")   # CoT: unmanned
            or names_airframe(raw_id, label, payload.get("type"), (payload.get("device") or {}).get("type"))):
        record["target_type"] = "uav"
    slot = _affiliation_slot(payload)
    if record.get("icao24") and slot == "unknown":
        # ADS-B traffic: same topic slot as dangausakis' ADS-B (civ/aircraft).
        slot, record["_entity"] = "civ", "aircraft"
    return record, dimension, slot



def decode(data: bytes, origin: str) -> list[tuple[dict, dict]]:
    """Bytes -> [(record, hints)]: what this protocol (a flat/nested JSON object or a batch with a position) says. No keys, no session; the translator
    (its route file) decides where the result goes. hints: dimension, slot, and the entity the record names."""
    try:
        payload = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return []
    out = []
    for single in expand_batch(payload) or [payload]:
        try:
            result = normalize(single, origin)
        except Exception as exc:  # noqa: BLE001 — one bad element must not drop the rest of a batch
            print("json translator decode error:", exc, flush=True)
            continue
        if result is not None:
            record, dimension, slot = result
            hints = {"dimension": dimension, "slot": slot}
            from protocols.vendors.random.radar_privacy import looks_like_sensor
            device = single.get("device")
            if looks_like_sensor(single.get("type"), single.get("kind"), single.get("role"), single.get("entity"), device.get("type") if isinstance(device, dict) else None):
                hints["privacy"] = "site"             # the record is a sensor's own position: the translator's sensor_privacy decides (hidden unless listed)
            out.append((record, hints))
    return out


encode = to_payload        # the encoder of this protocol sits in the same file
