#!/usr/bin/env python3
"""Aaronia AARTOS drone-tracking JSON on Zenoh -> normalized track records.

bridges/vendors/aaronia/aartos_bridge.py lands raw HTTP-stream samples, verbatim, under
``.../raw/aartos/<host>``. This translator decodes the vendor's documented
schema (Aaronia's "Drone Tracking JSON Format": Sample -> TrackState ->
trackings[]) into one canonical EFDI track record per currently-tracked
drone — same "one dedicated decoder per vendor" shape as
protocols/vendors/sapient/flex335.py, since (unlike MQTT) there is exactly
one decode target for this raw feed, not several sharing a transport.

Each finished track publishes to ``air/aartos/<affiliation>/uav``, matching
tak_layer.py's existing wildcard subscriptions ("air/**/hostile/uav/**" etc)
— no tak_layer.py change is needed for this vendor to render on the map.
Affiliation is derived straight from AARTOS's own alertLevel.

A drone that drops out of one sample's trackings[] gets a one-shot _delete
tombstone, tracked per source host so two independent RTSA-Suite instances
never cross-contaminate each other's track-ID space.
"""

from __future__ import annotations

import json
import math
import time


# alertLevel (vendor's own threat classification) -> the affiliation segment
# tak_layer.py's _TOPIC_COT wildcards already key off of. "warning" is AARTOS's
# own lowest-severity alert tier (below "defend"/"panic") — not yet a
# confirmed hostile act, so it maps to "unknown" rather than "hostile" to
# avoid over-calling a track before it's escalated.
_AFFILIATION = {
    "friendly": "friendly",
    "warning": "unknown",
    "defend": "hostile",
    "panic": "hostile",
    "unknown": "unknown",
    "info": "unknown",
    "ignore": "unknown",
}

# Stable identities per host, so a churned AARTOS trackID keeps the SAME CoT uid instead of minting a fresh one. RTSA-Suite PRO reassigns a new
# trackID to the same physical drone almost every poll cycle; diffing raw trackIDs forced a delete-then-recreate cycle in TAK, which raced against
# WinTAK's own CoT processing and could leave two or three markers visible for one real aircraft. A tracking takes the identity that had its
# trackID; one with an unknown trackID takes the nearest identity of its class (_entity_kind, "uav" or "unit") that is missing from this very
# sample and close enough to be it. Two drones in one sample are always two identities.
# host -> uid -> {"cls", "track_id", "last_seen", "lat", "lon", "hints"}
_identities: dict[str, dict[str, dict]] = {}
# The furthest a tracked object can have gone since its identity was last seen: this speed for the time gone, plus the sensor's own scatter
_CHURN_SPEED_MS = 80.0
_CHURN_SCATTER_M = 500.0

# Stable per-host antenna-site identity, same churn problem as
# _identities above but for antennaID instead of trackID: RTSA-Suite
# PRO reassigns a fresh antennaID to the same physical IsoLOG unit across
# samples (confirmed live — a single stationary antenna was showing as ~10
# stacked, identically-named CoT markers in WinTAK, one per antennaID it
# had cycled through). A surveyed antenna doesn't move between samples the
# way a detected track does, so identity here is by proximity — the same
# _distance_m() helper the antenna-fallback filter below already uses —
# rather than by _entity_kind, which has no meaning for a site.
# host -> [{"uid": str, "lat": float, "lon": float}]
_site_identity: dict[str, list[dict]] = {}

# Two samples of the SAME physical antenna land within GPS-survey jitter of
# each other (well under a meter, typically); two genuinely DIFFERENT
# antennas are expected to be much further apart than this. Deliberately
# tighter than _ANTENNA_FALLBACK_RADIUS_M below (40m, a different check —
# "is a drone fix suspiciously on top of an antenna" — not "is this the
# same antenna as last time").
_SITE_IDENTITY_RADIUS_M = 15.0


def _stable_site_uid(host: str, antenna_id, lat: float, lon: float) -> str:
    identities = _site_identity.setdefault(host, [])
    for ident in identities:
        if _distance_m(lat, lon, ident["lat"], ident["lon"]) < _SITE_IDENTITY_RADIUS_M:
            ident["lat"], ident["lon"] = lat, lon
            return ident["uid"]
    # Host-scoped, matching the track-identity fallback's own
    # "aartos-{host}-{id}" convention (_identities above) — bare
    # _site_key(antenna_id) has no host in it, so two independent
    # RTSA-Suite instances reporting the same small antennaID (a per-
    # installation index, not a globally unique value) would otherwise
    # collide onto one site marker.
    uid = "aartos-{}-{}".format(_key_segment(host), _key_segment(str(antenna_id)))
    identities.append({"uid": uid, "lat": lat, "lon": lon})
    return uid

# Seconds a class must be absent (using AARTOS's own sample timestamp, not
# wall-clock) before its identity is actually tombstoned. AARTOS's own
# detection is noisy enough to skip a class for one poll and pick it back up
# a second later even while the physical object never left; without this
# grace window that single-sample gap alone re-triggers the same
# delete/recreate churn the class-based identity exists to prevent.
_GONE_GRACE_S = 5.0


def _distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in meters (haversine)."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


# A single-antenna bearing-only fix (no real cross-fix from a second
# antenna) appears to default to reporting that antenna's own surveyed
# coordinates rather than a real triangulated point — confirmed live: a
# stationary drone's reported position repeatedly landed within a few
# meters of whichever IsoLOG site last reported a usable bearing. A
# reported drone position this close to any antenna site in the SAME
# sample is almost certainly this degenerate fallback, not a real fix —
# publishing it would visibly snap the marker onto a radar site. Skipped
# instead of relayed, so the marker holds its last real position rather
# than jumping to wherever a single antenna happens to be.
_ANTENNA_FALLBACK_RADIUS_M = 40.0

# An identity's "hints" are those of its last live track. A tombstone must reach the same tak_layer.py subscription the live track did (each
# affiliation/domain combination is its own separate Zenoh subscription there) — publishing every tombstone to one fixed topic meant a hostile or
# friendly track's delete never reached its own subscriber, leaving expired hostile/friendly markers stuck on the map until their stale timer ran out.

# categoryName values that identify the drone OPERATOR/controller position
# (RF/WiFi direction-finding of the control link) rather than the airframe
# itself — seen in this deployment's own /dronesdb category list, alongside
# airframe types like Drone/Fixedwing/Glider. These render as a ground unit,
# not a UAV, using the same alertLevel-derived affiliation as the drone.
# Matched case-insensitively — /dronesdb lists them capitalized ("WLAN",
# "Remote", "POA") but this set stays lowercase.
_OPERATOR_CATEGORIES = {"wlan", "remote", "poa"}


def _is_operator_track(tracking: dict) -> bool:
    return str(tracking.get("categoryName") or "").strip().lower() in _OPERATOR_CATEGORIES


def _velocity(tracking: dict) -> tuple[float | None, float | None]:
    """(speed_ms, heading_deg) from AARTOS's ENU (xyz)velocity, or (None, None)."""
    if not tracking.get("velocityValid"):
        return None, None
    east = tracking.get("xvelocity")
    north = tracking.get("yvelocity")
    if east is None or north is None:
        return None, None
    speed = math.hypot(east, north)
    heading = math.degrees(math.atan2(east, north)) % 360.0
    return round(speed, 3), round(heading, 2)


def _position(entry: dict) -> tuple[float, float] | None:
    try:
        lat, lon = float(entry["latitude"]), float(entry["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def tracking_to_track(tracking: dict, ref_ts: float) -> dict | None:
    """Map one AARTOS Tracking entry onto the fabric's canonical track dict.

    Position comes straight from the vendor's own lat/lon (already
    triangulated or projected by RTSA-Suite PRO) — unlike SAPIENT's
    range/bearing, no re-projection is needed here.
    """
    if not tracking.get("positionValid"):
        return None
    position = _position(tracking)
    if position is None:
        return None
    lat, lon = position

    track_id = tracking.get("trackID")
    alert = str(tracking.get("alertLevel") or "unknown").lower()
    track = {
        "_ts": ref_ts,
        "_src": "AARTOS",
        "uid": "aartos-{}".format(track_id),
        "lat_deg": round(lat, 7),
        "lon_deg": round(lon, 7),
        "callsign": tracking.get("droneName") or tracking.get("categoryName") or "AARTOS-{}".format(track_id),
        # Leading underscore keeps this out of track_views.object_type()'s
        # candidate-key scan — it already picks the topic's {entity} segment
        # below, and letting it double as {type} too produced .../uav/uav/
        # and .../unit/unit/ instead of a real type or the honest "unknown".
        "_entity_kind": "unit" if _is_operator_track(tracking) else "uav",
        "aartos_category": tracking.get("categoryName"),
        "aartos_alert_level": alert,
        "aartos_probability": tracking.get("probability"),
        "aartos_zone_ids": tracking.get("zoneIDs") or None,
    }
    elevation = tracking.get("elevation")
    if elevation is not None:
        track["geo_alt_m"] = round(elevation, 2)
    speed, heading = _velocity(tracking)
    if speed is not None:
        track["speed_ms"] = speed
        track["heading_deg"] = heading
    # predxpos/predypos are local ENU offsets in meters (same family as
    # xpos/ypos/zpos, all 0 for a stationary reference), NOT degrees — a
    # prior version of this decoder mislabeled them as
    # aartos_predicted_lat_deg/lon_deg and published them as if they were
    # real coordinates. Left out entirely rather than mistranslated:
    # projecting them into real lat/lon would need the antenna's own
    # azimuth/heading, which this decoder does not currently derive.
    return track


def track_to_tracking(track: dict) -> dict | None:
    """The reverse of `tracking_to_track`: one AARTOS Tracking entry from a canonical track (lat_deg, lon_deg, uid `aartos-<id>`, callsign, geo_alt_m, speed_ms and
    heading_deg as east/north velocity, aartos_category, aartos_alert_level, aartos_probability, aartos_zone_ids, `_entity_kind` unit for an operator category).
    None without a usable position."""
    try:
        lat, lon = float(track["lat_deg"]), float(track["lon_deg"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    suffix = str(track.get("uid") or "").split("aartos-", 1)[-1]
    tracking: dict = {"trackID": int(suffix) if suffix.isdigit() else suffix or "0", "trackValid": True, "positionValid": True, "latitude": lat, "longitude": lon,
                      "alertLevel": str(track.get("aartos_alert_level") or "unknown")}
    category = track.get("aartos_category") or ("remote" if track.get("_entity_kind") == "unit" else None)
    if category:
        tracking["categoryName"] = category
    if track.get("callsign"):
        tracking["droneName"] = track["callsign"]
    if track.get("geo_alt_m") is not None:
        tracking["elevation"] = float(track["geo_alt_m"])
    if track.get("speed_ms") is not None and track.get("heading_deg") is not None:
        radians = math.radians(float(track["heading_deg"]))
        tracking.update({"velocityValid": True, "xvelocity": float(track["speed_ms"]) * math.sin(radians), "yvelocity": float(track["speed_ms"]) * math.cos(radians)})
    if track.get("aartos_probability") is not None:
        tracking["probability"] = track["aartos_probability"]
    if track.get("aartos_zone_ids"):
        tracking["zoneIDs"] = track["aartos_zone_ids"]
    return tracking


def build_sample(tracks: list[dict], ref_ts: float | None = None, antennas: list[dict] | None = None) -> bytes:
    """One AARTOS sample document (`startTime`, `data.trackings[]`, and `data.antennas[]` only when the caller passes them: an antenna entry is a sensor
    site, so it is never added on its own), the reverse of what `run` reads. Tracks with no usable position are left out."""
    data: dict = {"trackings": [t for t in (track_to_tracking(track) for track in tracks) if t]}
    if antennas:
        data["antennas"] = antennas
    return json.dumps({"startTime": ref_ts if ref_ts is not None else time.time(), "data": data}, separators=(",", ":")).encode("utf-8")


def hints_for_track(track: dict) -> dict:
    """What a track says about where it belongs (domain, affiliation, entity) — see docs/13-topic-taxonomy.md. The translator route turns it into a key.

    An operator/controller position is a person standing on the ground, not an airframe: land/unit instead of air/uav.
    """
    affiliation = _AFFILIATION.get(track.get("aartos_alert_level", "unknown"), "unknown")
    if track.get("_entity_kind") == "unit":
        return {"event": "track", "domain": "land", "affiliation": affiliation, "entity": "unit"}
    return {"event": "track", "domain": "air", "affiliation": affiliation, "entity": "uav"}


def _site_key(antenna_id) -> str:
    return "aartos-{}".format(_key_segment(str(antenna_id)))


def _key_segment(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in value) or "_"


# Each antenna in a Sample carries its own surveyed position — publish it as a
# radar/sensor-site marker the same way protocols/vendors/asterix/cat.py does
# for CAT-34, on the exact topic shape tak_layer.py's dedicated radar-site
# subscriber already listens on ("land/*/radar/*/radar/**"). Bare JSON,
# no dual protobuf view: that subscriber explicitly only reads the plain view
# (see make_radar_status_handler's _NON_JSON_VIEWS filter), and there is no
# per-vendor schema for this — matching cat.py's own field names is what lets
# it render with zero tak_layer.py changes.
def antenna_to_site(antenna: dict, ref_ts: float) -> dict | None:
    position = _position(antenna)
    if position is None:
        return None
    lat, lon = position
    antenna_id = antenna.get("antennaID")
    if antenna_id is None:
        return None
    site = {
        "_ts": ref_ts,
        "_src": "AARTOS",
        "sensor_id": _site_key(antenna_id),
        # Also the site's {id} segment in site_topic() below (track_views'
        # object_id() checks "uid" first) — without it every site's {id}
        # fell back to "unknown", noise the source segment already disambiguates.
        "uid": _site_key(antenna_id),
        "sensor_name": antenna.get("antennaName") or "AARTOS",
        "lat_deg": round(lat, 7),
        "lon_deg": round(lon, 7),
        # IsoLOG antennas are RF direction-finders — they listen, they never
        # transmit — so tak_layer.py renders them with the Direction Finding
        # icon rather than the emitting-radar one. Always true for AARTOS.
        "passive": True,
    }
    elevation = antenna.get("elevation")
    if elevation is not None:
        site["geo_alt_m"] = round(elevation, 2)
    return site


def decode(data: bytes, origin: str = "") -> list[tuple[dict, dict]]:
    """One RTSA-Suite Sample -> [(record, hints)]. hints["event"] is `site` (an antenna position), `track`, or `delete` (a tombstone for an
    identity gone for the grace window; it carries the hints of that identity's last live track so it reaches the same key). No keys, no session:
    the route file beside this protocol decides where each event goes. origin is the host the sample came from; identities are kept per host."""
    try:
        payload = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return []
    host = origin or "unknown"
    out: list[tuple[dict, dict]] = []
    known = _identities.setdefault(host, {})

    if not isinstance(payload, dict):
        return []
    try:
        ref_ts = float(payload.get("startTime") or 0) or time.time()
    except (TypeError, ValueError):                  # a text time once stopped every later sample: times are compared below
        ref_ts = time.time()
    body = payload.get("data")

    def entries(name: str) -> list:
        """The objects of a list in the message: one odd entry, or a field that is no list, must not cost the others."""
        values = body.get(name) if isinstance(body, dict) else None
        return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []

    antenna_positions: list[tuple[float, float]] = []
    for antenna in entries("antennas"):
        site = antenna_to_site(antenna, ref_ts)
        if site is None:
            continue
        stable_uid = _stable_site_uid(host, antenna.get("antennaID"), site["lat_deg"], site["lon_deg"])
        site["sensor_id"] = stable_uid
        site["uid"] = stable_uid
        antenna_positions.append((site["lat_deg"], site["lon_deg"]))
        out.append((site, {"event": "site", "sensor_id": stable_uid}))

    current = []
    for tracking in entries("trackings"):
        track_id = tracking.get("trackID")
        if track_id is None or not tracking.get("trackValid", True):
            continue
        track = tracking_to_track(tracking, ref_ts)
        if track is not None:
            current.append((str(track_id), track))
    reported = {track_id for track_id, _ in current}
    taken: set[str] = set()

    # Known trackIDs first, so a churned one cannot take the identity of a drone that is still here under its own
    current.sort(key=lambda item: not any(ident["track_id"] == item[0] for ident in known.values()))
    for track_id, track in current:
        cls = track.get("_entity_kind") or "uav"
        lat, lon = track.get("lat_deg"), track.get("lon_deg")
        uid = _identity_for(known, taken, reported, track_id, cls, lat, lon, ref_ts, host)
        taken.add(uid)
        ident = known[uid]
        ident.update(track_id=track_id, last_seen=ref_ts)
        if lat is not None and lon is not None and any(
                _distance_m(lat, lon, alat, alon) < _ANTENNA_FALLBACK_RADIUS_M
                for alat, alon in antenna_positions):
            continue                                 # degenerate single-antenna fallback fix: the identity lives on, this position is not published
        ident.update(lat=lat, lon=lon)
        track["uid"] = uid
        ident["hints"] = hints_for_track(track)
        out.append((track, ident["hints"]))

    # Tombstone an identity only after it has been absent for a full grace window, not the instant one sample is missing it.
    # AARTOS's own detection is noisy enough that a single poll can briefly report zero trackings for an object that is still genuinely
    # present — tombstoning on that first miss just recreated the exact delete/recreate churn this identity scheme exists to avoid. The
    # tombstone carries the hints of the identity's last live track, so the translator sends it to the SAME key: a C2 layer holds one
    # subscription per affiliation/domain, and a tombstone sent anywhere else never reaches the subscriber that rendered the marker.
    for uid in [u for u, ident in known.items() if u not in taken and ref_ts - ident["last_seen"] >= _GONE_GRACE_S]:
        ident = known.pop(uid)
        # An identity that only ever matched the antenna-fallback filter (never published a real position) has no last hints:
        # still route by domain (unit -> land, everything else -> air).
        default = {"domain": "land", "affiliation": "unknown", "entity": "unit"} if ident["cls"] == "unit" \
            else {"domain": "air", "affiliation": "unknown", "entity": "uav"}
        out.append(({"uid": uid, "_ts": time.time(), "_delete": True}, dict(ident.get("hints") or default, event="delete")))
    return out


def _identity_for(known: dict, taken: set, reported: set, track_id: str, cls: str, lat, lon, now: float, host: str) -> str:
    """The uid of a tracking: the identity with its trackID, else the nearest one of its class that this sample lost, else a new one."""
    for uid, ident in known.items():
        if ident["track_id"] == track_id and ident["cls"] == cls and uid not in taken:
            return uid
    best, best_m = None, math.inf
    for uid, ident in known.items():
        if uid in taken or ident["cls"] != cls or ident["track_id"] in reported:
            continue
        if None in (lat, lon, ident.get("lat"), ident.get("lon")):
            distance = _CHURN_SCATTER_M              # no position to compare: possible, but any nearer one is better
        else:
            distance = _distance_m(lat, lon, ident["lat"], ident["lon"])
        if distance <= _CHURN_SCATTER_M + _CHURN_SPEED_MS * max(0.0, now - ident["last_seen"]) and distance < best_m:
            best, best_m = uid, distance
    if best is not None:
        return best
    uid = base = "aartos-{}-{}".format(host, track_id)
    extra = 1
    while uid in known:                              # the number is in use by an identity that has moved on to another trackID
        extra += 1
        uid = "{}-{}".format(base, extra)
    known[uid] = {"cls": cls, "track_id": track_id, "last_seen": now, "lat": None, "lon": None, "hints": None}
    return uid


encode = build_sample      # the encoder of this protocol sits in the same file
