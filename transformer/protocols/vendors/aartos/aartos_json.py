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

# Stable per-(host, _entity_kind) identity, so a churned AARTOS trackID
# keeps the SAME CoT uid instead of minting a fresh one. RTSA-Suite PRO
# reassigns a new trackID to the same physical drone almost every poll
# cycle; diffing raw trackIDs meant every reassignment forced a
# delete-then-recreate cycle in TAK, which raced against WinTAK's own CoT
# processing and could leave two or three markers visible for one real
# aircraft. Keying identity by _entity_kind ("uav" vs "unit") instead means
# the SAME marker just keeps updating in place across a trackID churn — no
# delete, no recreate, nothing for the client to race.
# host -> _entity_kind -> {"track_id": str, "uid": str, "last_seen": float}
_class_identity: dict[str, dict[str, dict]] = {}

# Stable per-host antenna-site identity, same churn problem as
# _class_identity above but for antennaID instead of trackID: RTSA-Suite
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
    # "aartos-{host}-{id}" convention (_class_identity above) — bare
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
_CLASS_GONE_GRACE_S = 5.0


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

# _entity_kind -> the exact topic its last live publish went to, kept
# alongside _class_identity. A tombstone must reach the same tak_layer.py
# subscription the live track did (each affiliation/domain combination is
# its own separate Zenoh subscription there) — publishing every tombstone
# to one fixed topic meant a hostile or friendly track's delete never
# reached its own subscriber and only ever cleared an "unknown" one,
# leaving expired hostile/friendly markers stuck on the map until their
# stale timer ran out.
_last_hints: dict[str, dict[str, dict]] = {}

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


def tracking_to_track(tracking: dict, ref_ts: float) -> dict | None:
    """Map one AARTOS Tracking entry onto the fabric's canonical track dict.

    Position comes straight from the vendor's own lat/lon (already
    triangulated or projected by RTSA-Suite PRO) — unlike SAPIENT's
    range/bearing, no re-projection is needed here.
    """
    if not tracking.get("positionValid"):
        return None
    lat, lon = tracking.get("latitude"), tracking.get("longitude")
    if lat is None or lon is None or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        return None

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
    lat, lon = antenna.get("latitude"), antenna.get("longitude")
    if lat is None or lon is None or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        return None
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
    class_identity = _class_identity.setdefault(host, {})

    ref_ts = payload.get("startTime") or time.time()
    body = payload.get("data") or {}
    trackings = body.get("trackings") or []
    now_classes: set[str] = set()

    antenna_positions: list[tuple[float, float]] = []
    for antenna in body.get("antennas") or []:
        site = antenna_to_site(antenna, ref_ts)
        if site is None:
            continue
        stable_uid = _stable_site_uid(host, antenna.get("antennaID"), site["lat_deg"], site["lon_deg"])
        site["sensor_id"] = stable_uid
        site["uid"] = stable_uid
        antenna_positions.append((site["lat_deg"], site["lon_deg"]))
        out.append((site, {"event": "site", "sensor_id": stable_uid}))

    last_hints = _last_hints.setdefault(host, {})

    for tracking in trackings:
        track_id = tracking.get("trackID")
        if track_id is None:
            continue
        if not tracking.get("trackValid", True):
            continue
        track = tracking_to_track(tracking, ref_ts)
        if track is None:
            continue
        cls = track.get("_entity_kind") or "uav"
        tid_str = str(track_id)
        lat, lon = track.get("lat_deg"), track.get("lon_deg")
        if lat is not None and lon is not None and any(
                _distance_m(lat, lon, alat, alon) < _ANTENNA_FALLBACK_RADIUS_M
                for alat, alon in antenna_positions):
            # Degenerate single-antenna fallback fix — keep the
            # identity alive (same bookkeeping a normal update would
            # do) so a filtered sample never tombstones it, but don't
            # publish this position.
            ident = class_identity.get(cls)
            if ident is None:
                ident = {"track_id": tid_str, "uid": "aartos-{}-{}".format(host, tid_str)}
                class_identity[cls] = ident
            ident["last_seen"] = ref_ts
            ident["track_id"] = tid_str
            now_classes.add(cls)
            continue
        ident = class_identity.get(cls)
        if ident is not None:
            # Same class already has a stable identity — reuse its uid
            # even if the raw trackID just churned to a new value, so
            # the marker keeps updating in place instead of being
            # deleted and recreated.
            uid = ident["uid"]
            ident["track_id"] = tid_str
        else:
            uid = "aartos-{}-{}".format(host, tid_str)
            ident = {"track_id": tid_str, "uid": uid}
            class_identity[cls] = ident
        ident["last_seen"] = ref_ts
        track["uid"] = uid
        hints = hints_for_track(track)
        out.append((track, hints))
        last_hints[cls] = hints
        now_classes.add(cls)

    # Tombstone a class's stable identity only after it has been absent
    # for a full grace window, not the instant one sample is missing it.
    # AARTOS's own detection is noisy enough that a single poll can
    # briefly report zero trackings for a class that is still genuinely
    # present — tombstoning on that first miss just recreated the exact
    # delete/recreate churn this identity scheme exists to avoid. The
    # tombstone carries the hints of the identity's last live track, so the
    # translator sends it to the SAME key: a C2 layer holds one subscription
    # per affiliation/domain, and a tombstone sent anywhere else never
    # reaches the subscriber that rendered the marker.
    for cls in list(class_identity):
        if cls in now_classes:
            continue
        ident = class_identity[cls]
        if ref_ts - ident.get("last_seen", 0) < _CLASS_GONE_GRACE_S:
            continue
        class_identity.pop(cls)
        tombstone = {"uid": ident["uid"], "_ts": time.time(), "_delete": True}
        # An identity that only ever matched the antenna-fallback filter (never published a real position) has no last hints:
        # still route by domain (unit -> land, everything else -> air).
        default = {"domain": "land", "affiliation": "unknown", "entity": "unit"} if cls == "unit" \
            else {"domain": "air", "affiliation": "unknown", "entity": "uav"}
        out.append((tombstone, dict(last_hints.pop(cls, default), event="delete")))
    return out


encode = build_sample      # the encoder of this protocol sits in the same file
