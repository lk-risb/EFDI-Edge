"""track_merge.py - which tracks show one object: tracks in, decisions out. No Zenoh, no topics, no environment read on import.

The gateway's fusion service (compose/protocols/vendors/random/fusion.py) is a thin layer over it that listens and announces on Zenoh;
direct mode (direct.py --merge) and any other program use it as it is:

    merge = TrackMerge()
    report = merge.report(track, About(source="radar-1", dimension="air"), now)
    report.track     the track, a radar one with the names of the aircraft it is
    report.hold      ids of the copies to stop drawing (merge.detail(id): the track each one was merged into)
    report.release   [(id, detail)]: copies to draw again

What is joined, and what never is. A drone drawn as an airliner is the worst error; two markers for one object is the safe one.
  1. Radar + ADS-B, by identity only: the same ICAO address, or the same discrete squawk at the same altitude, near by, with one candidate.
     Being close to an aircraft gives nothing its name.
  2. Two radars, by position and motion, under the rules of `_veto`.
  3. A device that says so itself: a SAPIENT fusion node, or a peer's copy with the ICAO address of our track (`DeclaredLinks`).
  4. Copies that carry the same address or distinctive name under another id (`TwinIndex`).
  5. Nothing else is ever joined by position.

A track says what measured it in `_kind`. The route file states it (`"kind"` of an output) and the engine writes it over whatever the data
claimed, so a sensor cannot call itself a radar. A track without a kind is passed on, but takes no names and is never joined by position.
"""

from __future__ import annotations

import math
import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from dataclasses import field as default

from protocols.vendors.random import identity
from translator.fusion.correlate import Correlator, Params

MEASURED = frozenset({"radar", "mlat", "system"})            # joined by position when they name their radar (SAC/SIC)
NAMED = MEASURED | {"telemetry", "detection"}                # may take the names of the ADS-B aircraft they are
KINDS = NAMED | {"adsb"}


@dataclass(frozen=True)
class About:
    """What the caller knows of a track besides its own fields."""
    source: str = ""            # the feed: two tracks of one feed are two objects
    dimension: str = ""         # air, land, sea or space
    affiliation: str = ""       # friendly, hostile or neutral when declared
    uav: bool = False
    fixed: bool = False         # a status, zone, event, sensor...: never a moving object


@dataclass
class Settings:
    enabled: bool = True             # joining copies of different sources
    air_m: float = 1500.0            # hard cap: air copies further apart are never one object
    surface_m: float = 150.0         # the same for land and sea
    alt_m: float = 300.0             # two altitudes further apart are two objects
    confirm_s: float = 5.0           # a pair must hold this long...
    confirm_n: int = 2               # ...over this many reports before it is merged
    max_age_s: float = 30.0          # a copy not heard for this long is forgotten
    ambiguity: float = 2.0           # d2: another copy of one source this close to the chosen one = ambiguous
    tick_s: float = 1.0              # the assignment runs at most this often, over every copy reported since
    ce_air_m: float = 50.0           # position error (one sigma) of a copy that states none
    ce_surface_m: float = 10.0
    bias_air_m: float = 300.0        # prior offset between two air sources; 0 = none learned
    bias_surface_m: float = 0.0      # land and sea units report GPS: no offset learned
    clock_s: float = 0.5             # prior clock offset between two sources; 0 = none learned
    fused_max_m: float = 1000.0      # the kept marker is moved to the combined position by at most this
    ce_sources: dict = default(default_factory=dict)      # source -> position error in metres, for feeds that state none
    adsb_age_s: float = 60.0         # an ADS-B track gives its names this long after it was last heard
    radar_position: bool = True      # a named radar track keeps the radar's position, else ADS-B's

    @classmethod
    def from_env(cls, env=os.environ) -> "Settings":
        """The FUSION_* variables (docs/07-service-reference.md); a missing one keeps the default."""
        out = cls()
        for name, variable in (("air_m", "MERGE_AIR_M"), ("surface_m", "MERGE_SURFACE_M"), ("alt_m", "MERGE_ALT_M"), ("confirm_s", "MERGE_CONFIRM_S"),
                               ("confirm_n", "MERGE_CONFIRM_N"), ("max_age_s", "MERGE_MAX_AGE_S"), ("ambiguity", "MERGE_AMBIGUITY"),
                               ("tick_s", "MERGE_TICK_S"), ("ce_air_m", "CE_AIR_M"), ("ce_surface_m", "CE_SURFACE_M"), ("bias_air_m", "BIAS_AIR_M"),
                               ("bias_surface_m", "BIAS_SURFACE_M"), ("clock_s", "CLOCK_SIGMA_S"), ("fused_max_m", "FUSED_MAX_M"),
                               ("adsb_age_s", "MAX_AGE_S")):
            if env.get("FUSION_" + variable):
                setattr(out, name, type(getattr(out, name))(env["FUSION_" + variable]))
        out.enabled = env.get("FUSION_CROSS_SOURCE", "1") != "0"
        out.radar_position = env.get("FUSION_RADAR_PREF", "1") != "0"
        out.ce_sources = _ce_sources(env.get("FUSION_CE_SOURCES", ""))
        return out


# Squawks many aircraft share at once (conspicuity, emergency, and the xx00 codes) never identify one
SQUAWK_KM = 3.7
_SHARED_SQUAWKS = {"1000", "2000", "7000", "7001", "7010", "1200", "1201"}

TWIN_TTL_S = 20.0            # a layer keeps holding a loose copy back this long after the last announcement
TWIN_FRESH_S = 120.0         # a keyed or loose track counts for this long after it was last seen
TWIN_NEAR_KM = 10.0
TWIN_ADDRESS_KM = 50.0       # a copy whose id reads like an ICAO address (reports can be two minutes apart)
TWIN_ALT_M = 1500.0          # further apart in height than a climb between two reports: not one aircraft, whatever the names say
_NAME_MIN_LEN = 8            # shorter or digit-free names ("unit", "N21") are too generic to match two objects on
# "48A5C6", "STATES:48A5C6", "Entity:aircraft:48a5c6". Not "DRONE-123456": an unknown word before the six characters names something else, and six
# plain digits are an address only behind a word that says so.
_HEX = re.compile(r"^(?:(?:states|entity|aircraft|adsb|ads-b|modes|mode-s|icao|icao24|hex|efdi|uid)[:_-])*([0-9a-f]{6})$", re.I)
_COUNTER = re.compile(r"^(track|target|trk|tgt|object|obj|contact|plot|unit|radar|sensor|detection|entity|id|no|nr)?[-_ #.]*\d+$")

BLIND_M = 500.0              # two air copies without a height on both (a 2-D radar) must agree tightly in distance, speed and heading instead
BLIND_SPEED = 0.15
BLIND_HEADING = 20.0


def _ce_sources(text: str) -> dict:
    """FUSION_CE_SOURCES="adsb=30,radar-vilnius=150": a one-sigma position error per source, for feeds that state none."""
    out = {}
    for part in text.split(","):
        name, _, value = part.partition("=")
        try:
            if name.strip() and float(value) > 0:
                out[name.strip()] = float(value)
        except ValueError:
            continue
    return out


def _address(text) -> str | None:
    text = str(text or "").strip()
    match = _HEX.match(text)
    return match.group(1).lower() if match and (len(text) > 6 or not text.isdigit()) else None


def _callsign(track: dict) -> str:
    return identity.name_key(track.get("callsign"))


def _name_key(track: dict) -> str | None:
    """The distinctive name of an object, or None when its names are too generic to match on: a counter ("track-0001") is every system's first
    target, and a label is often the model ("DJI Mavic 3"), which many objects share."""
    for field in ("callsign", "uid"):
        token = str(track.get(field) or "").split(":")[-1].strip().lower()
        if len(token) >= _NAME_MIN_LEN and re.search(r"\d", token) and re.search(r"[a-z]", token) and "/" not in token and not _COUNTER.match(token):
            return token
    return None


def _feed(track: dict, about: "About") -> tuple:
    """The feed a track came from. Two tracks of one feed are two objects, whatever they are called."""
    return about.source, str(track.get("_src") or ""), str(track.get("uid") or "").rpartition(":")[0]


def _rank(track: dict, about: About) -> int:
    return 2 * bool(about.affiliation) + any(track.get(key) is not None for key in ("heading_deg", "speed_ms"))


_UAV_WORD = re.compile(r"(?<![a-z])(uav|uas|suas|rpas|drones?|unmanned|quadcopter|multirotor|shahed|geran|lancet)(?![a-z])", re.I)


def is_uav(track: dict, about: About = About()) -> bool:
    """Whether the source itself calls this object an unmanned aircraft."""
    return about.uav or any(_UAV_WORD.search(str(track.get(key) or "").replace("_", " "))
                            for key in ("target_type", "type", "sapient_class", "classification", "aircraft_type", "emitter_category_str", "aartos_category"))


def _altitude_m(track: dict):
    """The track's altitude in metres from whatever field it carries, or None when it gives none (a 2-D radar)."""
    for field, scale in (("alt_m", 1.0), ("geo_alt_m", 1.0), ("baro_alt_m", 1.0), ("alt_baro_ft", 0.3048), ("alt_3d_ft", 0.3048),
                         ("alt_geom_ft", 0.3048), ("geo_alt_ft", 0.3048)):
        value = track.get(field)
        if value is not None:
            try:
                value = float(value) * scale
            except (TypeError, ValueError):
                continue
            if math.isfinite(value):
                return value
    return None


def _discrete_squawk(track: dict) -> str:
    """The track's Mode 3/A code when it can stand for one aircraft, else ''."""
    code = identity.squawk(track.get("squawk"))
    return code if code and not code.endswith("00") and code not in _SHARED_SQUAWKS else ""


def _km(lat1, lon1, lat2, lon2) -> float:
    a = (math.sin(math.radians(lat2 - lat1) / 2) ** 2
         + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


def _extrapolate_pos(lat, lon, speed_ms, heading_deg, dt_s):
    """Dead-reckon lat/lon forward by dt_s seconds. Returns (lat, lon) unchanged if no speed."""
    if lat is None or lon is None or not speed_ms:
        return lat, lon
    d  = speed_ms * dt_s
    R  = 6_371_000.0
    az = math.radians(heading_deg or 0)
    la = math.radians(lat)
    lo = math.radians(lon)
    la2 = math.asin(math.sin(la) * math.cos(d / R) +
                    math.cos(la) * math.sin(d / R) * math.cos(az))
    lo2 = lo + math.atan2(math.sin(az) * math.sin(d / R) * math.cos(la),
                          math.cos(d / R) - math.sin(la) * math.sin(la2))
    return math.degrees(la2), math.degrees(lo2)


def _heading_diff(a, b) -> float:
    diff = abs(a - b) % 360
    return 360 - diff if diff > 180 else diff


def _twin_facts(track: dict, about: About = About()) -> tuple:
    return _altitude_m(track), is_uav(track, about), about.dimension, _affiliation_of(track, about)


def _sides_differ(a: str, b: str) -> bool:
    """Hostile is never folded into something not called hostile; two other declared sides must agree."""
    return a != b and ("hostile" in (a, b) or bool(a and b))


def _heights_differ(a: tuple, b: tuple) -> bool:
    return a[0] is not None and b[0] is not None and abs(a[0] - b[0]) > TWIN_ALT_M


def _twins_differ(loose: tuple, keyed: tuple) -> bool:
    """A loose copy that cannot be the ICAO-keyed aircraft whose name it carries: its source calls it a drone, it is not in the air, it has another
    side, or the heights are far apart."""
    return (loose[1] and not keyed[1]) or loose[2] not in ("", "air") or _sides_differ(loose[3], keyed[3]) or _heights_differ(loose, keyed)


class TwinIndex:
    """Copies of one object under different ids: observe() every track; it returns the uids of the copies to stop drawing.

    An aircraft can arrive keyed by its ICAO address and again as a unit whose id or callsign is that address ("48A5C6"), or as a copy with
    the same callsign near by. The copy without the address goes; nothing keyed by an address ever does. Objects with no address at all are
    matched by the distinctive last part of their name ("minerva:deltaquad-5" and "telemetry:deltaquad-5") in one dimension, near by; of such
    a group the copy that declares the most (an affiliation, then motion) stays, ties go to the smaller uid."""

    def __init__(self):
        self._keyed: dict = {}      # icao24 -> (seen, lat, lon, callsign, facts)
        self._by_call: dict = {}    # callsign -> (seen, lat, lon, icao24, facts)
        self._loose: dict = {}      # uid -> (seen, address read from uid/callsign, lat, lon, callsign, facts)
        self._named: dict = {}      # (dimension, name) -> {uid: (seen, lat, lon, rank, facts)}
        self._lock = threading.Lock()

    def observe(self, track: dict, now: float | None = None, about: About = About()) -> list:
        now = time.time() if now is None else now
        lat, lon = track.get("lat_deg"), track.get("lon_deg")
        uid = track.get("uid") or track.get("icao24")      # an ADS-B track is keyed by its address and may carry no uid
        if (track.get("_delete") or lat is None or lon is None or not uid or track.get("geometry")
                or str(uid).endswith("-TRAIL")):
            return []
        callsign = _callsign(track)
        icao = str(track.get("icao24") or "").strip().lower()
        facts = _twin_facts(track, about)
        with self._lock:
            if icao:
                self._keyed[icao] = (now, lat, lon, callsign, facts)
                if len(callsign) >= 4:
                    self._by_call[callsign] = (now, lat, lon, icao, facts)
                return [u for u, entry in list(self._loose.items()) if self._is_twin(entry, now)]
            self._loose[str(uid)] = (now, _address(uid) or _address(track.get("callsign")), lat, lon, callsign, facts)
            self._forget(now)
            if self._is_twin(self._loose[str(uid)], now):
                return [str(uid)]
            return self._named_twins(track, str(uid), lat, lon, about, now)

    def _named_twins(self, track: dict, uid: str, lat, lon, about, now) -> list:
        name = _name_key(track)
        if name is None:
            return []
        group = self._named.setdefault((about.dimension, name), {})
        group[uid] = (now, lat, lon, _rank(track, about), _twin_facts(track, about), _feed(track, about))
        for member in [m for m, v in group.items() if now - v[0] > TWIN_FRESH_S]:
            group.pop(member)
        best = min(group, key=lambda m: (-group[m][3], m))
        kept = group[best]
        return [m for m, v in group.items()
                if m != best and v[5] != kept[5] and v[4][1] == kept[4][1] and not _sides_differ(v[4][3], kept[4][3])
                and _km(v[1], v[2], kept[1], kept[2]) <= TWIN_NEAR_KM and not _heights_differ(v[4], kept[4])]

    def _is_twin(self, entry, now) -> bool:
        seen, address, lat, lon, callsign, facts = entry
        if now - seen > TWIN_FRESH_S:
            return False
        keyed = self._keyed.get(address) if address else None
        if (keyed and now - keyed[0] <= TWIN_FRESH_S and _km(lat, lon, keyed[1], keyed[2]) <= TWIN_ADDRESS_KM
                and not _twins_differ(facts, keyed[4])):
            return True
        same = self._by_call.get(callsign) if len(callsign) >= 4 else None
        return bool(same and now - same[0] <= TWIN_FRESH_S and _km(lat, lon, same[1], same[2]) <= TWIN_NEAR_KM
                    and not _twins_differ(facts, same[4]))

    def _forget(self, now) -> None:
        for table in (self._keyed, self._by_call, self._loose):
            for key in [k for k, v in table.items() if now - v[0] > 3600]:
                table.pop(key, None)
        for key in [k for k, group in self._named.items() if all(now - v[0] > 3600 for v in group.values())]:
            self._named.pop(key, None)


class HeldBack:
    """The drawing side: hold() and release() what a merge decided, is_suppressed(track) before drawing a track."""

    def __init__(self, ttl_s: float = TWIN_TTL_S):
        self._ttl = ttl_s
        self._pruned = 0.0
        self._until: dict = {}
        self._also: dict = {}           # kept uid -> {source of a merged copy: time the announcement runs out}
        self._fused: dict = {}          # kept uid -> (dlat, dlon, ce_m, time the announcement runs out): move the marker to the combined position
        self._lock = threading.Lock()

    def hold(self, uid: str, detail: dict, now: float | None = None) -> None:
        now = time.time() if now is None else now
        keeper, source = detail.get("keeper"), detail.get("source")
        with self._lock:
            if now - self._pruned > 60:                 # what ran out is forgotten, or a long run keeps every id it ever saw
                self._pruned = now
                self._until = {k: until for k, until in self._until.items() if until > now}
                self._also = {k: left for k, entries in self._also.items() if (left := {s: until for s, until in entries.items() if until > now})}
                self._fused = {k: entry for k, entry in self._fused.items() if entry[3] > now}
            self._until[str(uid)] = now + self._ttl
            if keeper and source:
                self._also.setdefault(str(keeper), {})[str(source)[:40]] = now + self._ttl
                try:
                    dlat, dlon, ce = float(detail["fused_dlat"]), float(detail["fused_dlon"]), float(detail.get("fused_ce_m") or 0.0)
                    if math.isfinite(dlat) and math.isfinite(dlon) and abs(dlat) < 0.02 and abs(dlon) < 0.05:
                        self._fused[str(keeper)] = (dlat, dlon, ce, now + self._ttl)
                except (KeyError, TypeError, ValueError):
                    pass

    def release(self, uid: str, detail: dict) -> None:
        """The copy is its own object again: draw it now, not when the hold runs out."""
        with self._lock:
            self._until.pop(str(uid), None)
            if detail.get("keeper") and detail.get("source"):
                self._also.get(str(detail["keeper"]), {}).pop(str(detail["source"])[:40], None)

    def also_reported_by(self, track: dict, now: float | None = None) -> list:
        """The sources of copies merged into this track (sorted), so the marker can say it is not the only report."""
        now = time.time() if now is None else now
        uid = str(track.get("uid") or track.get("icao24") or "")
        with self._lock:
            entries = self._also.get(uid, {})
            for source in [k for k, until in entries.items() if until <= now]:
                entries.pop(source)
            return sorted(entries)

    def fused_position(self, track: dict, now: float | None = None) -> dict | None:
        """The kept copy moved to the combined position of the copies merged into it: {"lat_deg", "lon_deg", "position_ce_m"}, or None
        when nothing is merged into it. The merge gives the offset (combined minus kept), applied to each new report of the kept copy."""
        now = time.time() if now is None else now
        uid = str(track.get("uid") or track.get("icao24") or "")
        with self._lock:
            entry = self._fused.get(uid)
            if entry is None or entry[3] <= now or not self._also.get(uid):
                self._fused.pop(uid, None)
                return None
        try:
            lat, lon = float(track["lat_deg"]), float(track["lon_deg"])
        except (KeyError, TypeError, ValueError):
            return None
        return {"lat_deg": lat + entry[0], "lon_deg": lon + entry[1], "position_ce_m": entry[2]}

    def is_suppressed(self, track: dict, now: float | None = None) -> bool:
        if track.get("icao24") or not track.get("uid"):
            return False
        now = time.time() if now is None else now
        with self._lock:
            return self._until.get(str(track["uid"]), 0.0) > now


def _affiliation_of(track: dict, about: About) -> str:
    stated = about.affiliation or str(track.get("affiliation") or "").lower()
    return stated if stated in ("friendly", "hostile", "neutral") else ""


def _identity_of(track: dict) -> dict:
    """The identifiers a track carries besides its position, normalised: two tracks that BOTH carry one and differ are two objects."""
    out = {}
    for field in ("mmsi", "callsign", "registration"):
        value = identity.name_key(track.get(field) or track.get("peer_" + field))
        if value:
            out[field] = value
    if _discrete_squawk(track):
        out["squawk"] = _discrete_squawk(track)
    return out


def _ce_of(track: dict, configured: float | None = None):
    """One-sigma horizontal position error in metres: the copy's own (`ce_m`/`ce`), the standard deviation an ASTERIX radar states per axis
    (I062/500, I020/500, I011/500), a 95 % radius (ADS-B NACp, SAPIENT), the value configured for its source, or None (the dimension's default)."""
    axes = [track.get("pos_accuracy_x_m"), track.get("pos_accuracy_y_m")]
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0 for v in axes):
        return float(max(axes))
    for key, scale in (("ce_m", 1.0), ("ce", 1.0), ("position_accuracy_m", 1 / 2.4477), ("position_uncertainty_m", 1 / 2.4477)):
        value = track.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0:
            return float(value) * scale
    return configured


def _report_time(track: dict, now: float) -> float:
    """The time the position is valid: the track's own `_ts` when it is plausible (within a minute behind, 5 s ahead), else arrival."""
    ts = track.get("_ts")
    if isinstance(ts, (int, float)) and not isinstance(ts, bool) and now - 60.0 <= ts <= now + 5.0:
        return float(ts)
    return now


def _contradiction(s: Settings, x: dict, y: dict) -> str | None:
    """What two copies say about themselves that cannot both be true of one object; None when nothing does."""
    if x["dim"] != y["dim"]:
        return "dimension"
    if x["aff"] and y["aff"] and x["aff"] != y["aff"]:
        return "affiliation"
    if x["keyed"] and y["keyed"] and x["keyed"] != y["keyed"]:
        return "two-icao"                       # two addresses are two aircraft
    if x["simulated"] != y["simulated"]:
        return "simulated"
    if (x["uav"] and y["transponder"] and not y["uav"]) or (y["uav"] and x["transponder"] and not x["uav"]):
        return "class"                          # a drone is not the aircraft that answers with a transponder
    if x["dim"] == "air" and x["alt"] is not None and y["alt"] is not None and abs(x["alt"] - y["alt"]) > s.alt_m:
        return "altitude"                       # a drone under an airliner is not the airliner
    same_address = bool(x["keyed"]) and x["keyed"] == y["keyed"]          # it outranks the names: feeds write one flight as LO123 and LOT123
    if not same_address and any(x["ident"][k] != y["ident"][k] for k in x["ident"] if k in y["ident"]):
        return "identity"                       # two different MMSI, call signs, registrations or squawks are two objects, however close
    if x["speed_known"] and y["speed_known"] and abs(x["speed"] - y["speed"]) > max(5.0, 0.3 * max(x["speed"], y["speed"])):
        return "speed"                          # a hovering or parked one beside a moving one is not the moving one
    if x["heading"] is not None and y["heading"] is not None and x["speed"] > 2 and y["speed"] > 2 \
            and _heading_diff(x["heading"], y["heading"]) > 45.0:
        return "heading"
    if _apart_m(x, y) > (s.air_m if x["dim"] == "air" else s.surface_m):
        return "distance"
    return None


def _apart_m(x: dict, y: dict) -> float:
    """How far apart two copies are, both moved on to the later one's time."""
    t = max(x["t"], y["t"])
    la, lo = _extrapolate_pos(x["lat"], x["lon"], x["speed"], x["heading"], t - x["t"])
    lb, ob = _extrapolate_pos(y["lat"], y["lon"], y["speed"], y["heading"], t - y["t"])
    return _km(la, lo, lb, ob) * 1000.0


def _veto(s: Settings, a, b) -> str | None:
    """The hard rules for a merge by position: a reason when copies a and b must stay two objects, whatever correlate.py computes."""
    x, y = a.attrs, b.attrs
    if a.source == b.source:
        return "same-source"                    # a radar does not report one target twice
    if x["keyed"] and y["keyed"]:
        return "two-icao"                       # one address already is one marker
    if x["transponder"] != y["transponder"] or bool(x["keyed"]) != bool(y["keyed"]):
        # An aircraft without a transponder (a military one, a drone) beside an airliner would vanish behind it. Only an equal discrete
        # squawk says that an address-less copy is that aircraft.
        if not x["ident"].get("squawk") or x["ident"].get("squawk") != y["ident"].get("squawk"):
            return "transponder"
    reason = _contradiction(s, x, y)
    named = any(k in y["ident"] for k in x["ident"])                  # both carry the same name (a different one is a contradiction)
    if reason or named or x["dim"] != "air" or (x["alt"] is not None and y["alt"] is not None):
        return reason
    if not (x["speed_known"] and y["speed_known"] and x["heading"] is not None and y["heading"] is not None):
        return "no-agreement"                   # neither height nor motion says that these are one object: near is not enough
    if (abs(x["speed"] - y["speed"]) > max(5.0, BLIND_SPEED * max(x["speed"], y["speed"]))
            or _heading_diff(x["heading"], y["heading"]) > BLIND_HEADING or _apart_m(x, y) > BLIND_M):
        return "no-agreement"
    return None


class DeclaredLinks:
    """Copies that a device itself says are one object. observe() returns the pairs (hidden uid -> kept uid) the reported track is part of.

    A SAPIENT fusion node lists the detections its track was made from (`associated_detection`), or the original names the fused one
    (`derived_detection`): the fused track is kept. A relation of another kind (none, parent, child, sibling) is not the same object.
    A peer's track with the ICAO address of one of ours is a copy of it: ours is kept, always.
    CAT-062 composed track numbers are not used: the decoder does not read them and their unit numbers are not SAC/SIC."""

    def __init__(self, settings: Settings):
        self._s = settings
        self._rows: dict = {}          # uid -> {"own": tokens, "claims": tokens, "rank": sort key, "attrs": ..., "source": ..., "seen": time}
        self._by: dict = {}            # token -> uids that own or claim it
        self.pairs: dict = {}          # hidden uid -> (kept uid, source of the hidden one)
        self._aged = 0.0

    @staticmethod
    def tokens(track: dict) -> tuple[set, set]:
        peer, own, claims = str(track.get("peer") or ""), set(), set()
        if track.get("sapient_message_type") == "detection_report" and track.get("sensor_id" if not peer else "peer_sensor_id"):
            scope = "sapient:{}/".format(peer)                  # a peer's fusion node speaks for that peer's detections only
            own.add("{}{}/{}".format(scope, track.get("sensor_id") or track.get("peer_sensor_id"), track.get("object_id")))
            for key in ("sapient_associated_detections", "sapient_derived_detections"):
                claims |= {"{}{}/{}".format(scope, d.get("node_id"), d.get("object_id")) for d in track.get(key) or []
                           if isinstance(d, dict) and not d.get("association_type")}
        if peer and track.get("peer_icao24"):
            claims.add("icao:" + str(track["peer_icao24"]).strip().lower())
        elif track.get("icao24"):
            own.add("icao:" + str(track["icao24"]).strip().lower())
        return own, claims

    def forget(self, uid: str) -> None:
        row = self._rows.pop(uid, None)
        for token in (row["own"] | row["claims"]) if row else ():
            self._by.get(token, set()).discard(uid)
            if not self._by.get(token):
                self._by.pop(token, None)

    def observe(self, uid: str, track: dict, attrs: dict, source: str, now: float) -> dict:
        self.forget(uid)
        if now - self._aged > 60:
            self._aged = now
            for old in [u for u, row in self._rows.items() if now - row["seen"] > 10 * self._s.max_age_s]:
                self.forget(old)
        own, claims = self.tokens(track)
        if not own and not claims:
            return {}
        fused = 0 if track.get("sapient_associated_detections") else 2 if track.get("sapient_derived_detections") else 1
        self._rows[uid] = {"own": own, "claims": claims, "attrs": attrs, "source": source, "seen": now,
                           "rank": (attrs["peer"], not attrs["keyed"], fused, uid)}
        for token in own | claims:
            self._by.setdefault(token, set()).add(uid)
        out = {}
        for other in {u for token in own | claims for u in self._by[token]} - {uid}:
            mate = self._rows[other]
            if now - mate["seen"] > self._s.max_age_s:
                self.forget(other)
                continue
            if not (claims & mate["own"] or mate["claims"] & own) or _contradiction(self._s, attrs, mate["attrs"]):
                continue
            kept, hidden = sorted((uid, other), key=lambda u: self._rows[u]["rank"])
            if self._rows[hidden]["attrs"]["keyed"] and not self._rows[hidden]["attrs"]["peer"]:
                continue                                       # an ICAO-keyed aircraft of ours is never hidden
            out[hidden] = kept
        for hidden, kept in out.items():
            self.pairs[hidden] = (kept, self._rows[hidden]["source"])
        return out

    def drain_ended(self, uid: str, now_pairs: dict) -> list:
        """Pairs of the reported track that no longer hold: [(hidden uid, {"keeper", "source"})]."""
        gone = [h for h, (kept, _) in self.pairs.items() if uid in (h, kept) and now_pairs.get(h) != kept]
        return [(h, {"keeper": self.pairs[h][0], "source": self.pairs.pop(h)[1]}) for h in gone]


class CrossSourceIndex:
    """One target reported by several sources: observe() every track; it returns the uids of the copies merged into another track. Two ways
    only: a device says so (DeclaredLinks), or two radars measure it: correlate.Correlator decides
    which radar copies are one object, and this class adds the hard rules (_veto), the ambiguity rule, the confirmation hold and the
    choice of the kept copy."""

    def __init__(self, settings: Settings | None = None, trace_max: int = 0):
        self._s = s = settings or Settings()
        self._corr = Correlator(Params(default_ce_m={"air": s.ce_air_m, "surface": s.ce_surface_m}, stale_s=s.max_age_s,
                                       bias_sigma_m={"air": s.bias_air_m, "surface": s.bias_surface_m},
                                       time_sigma_s=s.clock_s, trace_max=trace_max), veto=lambda a, b: _veto(s, a, b))
        self._last_tick = -math.inf
        self._rows: set = set()            # uids reported since the last review
        self._pairs: dict = {}             # loser uid -> keeper uid (announced)
        self._keepers: dict = {}           # keeper uid -> {loser uids}: the reverse of _pairs
        self._pending: dict = {}           # loser uid -> [system, first seen, reports, last seen]: merged only after the pair has held
        self._detail: dict = {}            # loser uid -> {"keeper": uid, "source": source of the loser} for the announcement
        self.decisions: deque = deque(maxlen=1000)   # merge and release records, for the verbose log
        self.released: dict = {}           # loser uid -> its last detail, released since the caller last drained it: draw them again now
        self._links = DeclaredLinks(s)
        self._lock = threading.Lock()

    def radar_of(self, track: dict, _about: About) -> str:
        """The radar (SAC/SIC) this track was measured by, else ''. Only these are joined by position: they measure the same thing in the
        same way. The feed is not enough: two radars can share one."""
        if track.get("_kind") not in MEASURED or track.get("peer") or track.get("sac") is None or track.get("sic") is None:
            return ""
        return "radar {}/{}".format(track["sac"], track["sic"])

    def describe(self, uid: str) -> dict:
        """Where a merged copy went: the track it was merged into and the source it came from."""
        with self._lock:
            if str(uid) in self._links.pairs:
                return dict(zip(("keeper", "source"), self._links.pairs[str(uid)]))
            return dict(self._detail.get(str(uid), {}))

    def kept_for(self, uid: str) -> str:
        """The track a radar copy is drawn as: the one it was merged into, else itself."""
        with self._lock:
            return self._pairs.get(str(uid), str(uid))

    def fused(self, uid: str) -> dict:
        """How far the combined position of a merged copy's group lies from the kept copy (degrees, capped), for the C2 marker."""
        with self._lock:
            keeper = self._pairs.get(str(uid))
            name = self._corr.system_of.get(keeper) if keeper else None
            if not name or keeper not in self._corr.entities:
                return {}
            t = max(self._corr.entities[k].t for k in self._corr.systems[name])
            est = self._corr.estimate(name, t)
            lat, lon = self._corr.position(keeper, t)
            if _km(lat, lon, est["lat"], est["lon"]) * 1000.0 > self._s.fused_max_m:
                return {}
            return {"fused_dlat": est["lat"] - lat, "fused_dlon": est["lon"] - lon, "fused_ce_m": round(est["ce_m"], 1)}

    def trace(self) -> list:
        """The correlator's trace records (kept only when trace_max > 0)."""
        with self._lock:
            return list(self._corr.trace)

    def snapshot(self) -> dict:
        with self._lock:
            return {"correlator": self._corr.snapshot(), "pairs": dict(self._pairs), "pending": dict(self._pending)}

    def forget(self, uid: str) -> None:
        with self._lock:
            self._drop(uid)

    def _drop(self, uid: str) -> None:
        self._corr.forget(uid)
        self._release_involving(uid)
        self._pending.pop(uid, None)
        self._rows.discard(uid)
        self._links.forget(uid)
        self.released.update(self._links.drain_ended(uid, {}))

    def observe(self, track: dict, now: float | None = None, about: About = About()) -> list:
        """The uids of copies that duplicate another source's track; empty most of the time."""
        if not self._s.enabled:
            return []
        now = time.time() if now is None else now
        uid = str(track.get("uid") or track.get("icao24") or "")
        if not uid:
            return []
        if track.get("_delete"):
            self.forget(uid)
            return []
        dim = about.dimension
        lat, lon = track.get("lat_deg"), track.get("lon_deg")
        if (not dim or dim == "space" or lat is None or lon is None or track.get("geometry") or uid.endswith("-TRAIL")
                or (track.get("sensor_id") and not track.get("object_id"))          # a sensor's own marker; with an object id it is a detection
                or track.get("is_online") is not None or about.fixed):
            return []
        try:
            lat, lon = float(lat), float(lon)
            speed = float(track.get("speed_ms") or 0.0)
            heading = track.get("heading_deg")
            heading = None if heading is None else float(heading)
        except (TypeError, ValueError):
            return []
        if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and math.isfinite(speed) and math.isfinite(heading or 0.0)):
            return []                                          # NaN compares as "no contradiction" with everything
        radar = self.radar_of(track, about)
        source = radar or about.source
        if not source:
            return []
        t = _report_time(track, now)
        keyed = str(track.get("icao24") or track.get("peer_icao24") or "").strip().lower()
        attrs = {"dim": dim, "aff": _affiliation_of(track, about), "keyed": keyed, "peer": bool(track.get("peer")), "rank": _rank(track, about),
                 "alt": _altitude_m(track), "speed": speed, "speed_known": track.get("speed_ms") is not None, "heading": heading,
                 "ident": _identity_of(track), "simulated": bool(track.get("simulated")), "lat": lat, "lon": lon, "t": t,
                 "uav": is_uav(track, about), "transponder": bool(keyed or str(track.get("squawk") or "").strip() not in ("", "0000")
                                                              or (radar and track.get("callsign")))}
        with self._lock:
            linked = self._links.observe(uid, track, attrs, source, now)
            self.released.update(self._links.drain_ended(uid, linked))
        # A tentative track may be noise, and a coasting one is the radar's guess, not a measurement: neither joins two objects.
        if not radar or track.get("confirmed") is False or track.get("coasting") or track.get("coasted"):
            return sorted(linked)
        with self._lock:
            if self._corr.ingest(uid, source, dim, t, lat, lon, ce=_ce_of(track, self._s.ce_sources.get(source)),
                                 course=heading if track.get("speed_ms") is not None else None,
                                 speed=speed if heading is not None and track.get("speed_ms") is not None else None, attrs=attrs):
                self._rows.add(uid)
            if now - self._last_tick >= self._s.tick_s:
                self._last_tick = now
                before = len(self._corr.entities)
                changed = self._corr.tick(now)
                if len(self._corr.entities) != before:          # the tick dropped stale copies: release their pairs
                    for gone in [k for k in list(self._pairs) + list(self._keepers) if k not in self._corr.entities]:
                        self._release_involving(gone)
                        self._pending.pop(gone, None)
                self._review(now, self._rows | set(changed))
                self._rows = set()
            keeper = self._pairs.get(uid) or (uid if uid in self._keepers else None)
            return sorted(set(linked) | self._keepers.get(keeper, set())) if keeper else sorted(linked)

    # The review after each tick: which merged copies are announced.

    def _review(self, now: float, touched: set) -> None:
        corr = self._corr
        names = {corr.system_of.get(k) for k in touched} - {None}
        for k in touched:
            name = corr.system_of.get(k)
            if name is None or len(corr.systems[name]) < 2:
                self._release_involving(k)
                self._pending.pop(k, None)
        for name in sorted(names):
            if name in corr.systems:
                self._review_system(name, now, touched)

    def _ambiguous(self, members: list) -> bool:
        """Another copy of one member's source fits a second member almost as well as that member does: two targets, or one, cannot be
        told apart (a pair, a convoy): merge nothing."""
        corr = self._corr
        inside = {m.key for m in members}
        for a in members:
            for b in members:
                if a is b or a.source == b.source:
                    continue
                d_ab = corr.pair_d2(a, b)
                for key in corr._near(a):
                    x = corr.entities.get(key)
                    if x is None or key in inside or x.source != b.source or _veto(self._s, a, x):
                        continue
                    if corr.pair_d2(a, x) < d_ab + self._s.ambiguity:
                        return True
        return False

    def _review_system(self, name: str, now: float, touched: set) -> None:
        corr = self._corr
        members = [corr.entities[k] for k in sorted(corr.systems[name])]
        uids = {m.key for m in members}
        if self._ambiguous(members):
            for m in members:
                if m.key in self._pairs or m.key in self._keepers:
                    self.decisions.append({"stage": "release", "a": m.key, "b": name, "test": "ambiguous", "pass": False})
                self._release_involving(m.key)
                self._pending.pop(m.key, None)
            return
        held = [m for m in members if m.key in self._keepers and m.key not in self._pairs]
        keeper = held[0] if len(held) == 1 else min(members, key=lambda m: (not m.attrs["keyed"], -m.attrs["rank"], m.key))
        need_s, need_n = self._s.confirm_s, self._s.confirm_n
        if len(members) > 2:
            need_s, need_n = need_s / 2, max(1, need_n - 1)
        for loser in [k for k in self._keepers.get(keeper.key, set()) if k not in uids]:
            self._release(loser)
        for m in members:
            uid = m.key
            if m is keeper or m.attrs["keyed"]:
                if uid in self._pairs:
                    self._release(uid)
                continue
            if uid in self._pairs:
                if self._pairs[uid] != keeper.key:
                    self._pair_set(uid, keeper.key)          # the group stands, its kept copy changed
                    self._detail[uid] = {"keeper": keeper.key, "source": m.source}
                continue
            record = self._pending.get(uid)
            if record is None or record[0] != name or now - record[3] > self._s.max_age_s:
                record = self._pending[uid] = [name, now, 0, now]
            if touched & uids:                                 # one more report in which the group still agrees
                record[2] += 1
                record[3] = now
            if now - record[1] < need_s or record[2] < need_n:
                continue
            self._pending.pop(uid, None)
            self._pair_set(uid, keeper.key)
            self._detail[uid] = {"keeper": keeper.key, "source": m.source}
            self.decisions.append({"stage": "merge", "a": uid, "b": keeper.key, "test": "confirm", "value": round(corr.pair_d2(m, keeper), 3),
                                   "limit": corr.p.new_cost, "pass": True, "sources": sorted(x.source for x in members)})

    def _pair_del(self, loser: str) -> None:
        keeper = self._pairs.pop(loser, None)
        if keeper is not None:
            losers = self._keepers.get(keeper)
            if losers is not None:
                losers.discard(loser)
                if not losers:
                    del self._keepers[keeper]

    def _pair_set(self, loser: str, keeper: str) -> None:
        self._pair_del(loser)
        self._pairs[loser] = keeper
        self._keepers.setdefault(keeper, set()).add(loser)

    def _release(self, loser_uid: str) -> None:
        if loser_uid in self._pairs:
            self.released[loser_uid] = dict(self._detail.get(loser_uid, {}))
        self._pair_del(loser_uid)
        self._detail.pop(loser_uid, None)

    def drain_released(self) -> list:
        """The losers released since the last call (once each), as (uid, {"keeper", "source"}): announce them so a layer stops holding
        them back at once."""
        with self._lock:
            out = sorted((uid, detail) for uid, detail in self.released.items()
                         if uid not in self._pairs and uid not in self._links.pairs)
            self.released = {}
            return out

    def _release_involving(self, uid: str) -> None:
        losers = set(self._keepers.get(uid, ()))
        if uid in self._pairs:
            losers.add(uid)
        for loser in losers:
            self._release(loser)


class TransponderNames:
    """Rule 1: saw() every ADS-B track; name() gives a radar track the names of the aircraft it is."""

    _FIELDS = ("callsign", "registration", "aircraft_type", "icao24", "squawk", "origin", "destination", "operator", "route", "rssi_db",
               "emitter_category_str", "on_ground")
    _SUPPLEMENT = ("vertical_rate_ms",)            # only when the radar does not give it
    _RADAR_FIELDS = ("lat_deg", "lon_deg", "alt_m", "alt_baro_ft", "alt_3d_ft", "speed_ms", "heading_deg", "range_nm", "azimuth_deg", "sac",
                     "sic", "track_num", "radar_id", "tod_s")

    def __init__(self, settings: Settings):
        self._s = settings
        self._tracks: dict = {}         # ICAO address or uid -> (heard at, track)
        self._by_squawk: dict = {}      # discrete squawk -> the keys that used it
        self._aged = 0.0
        self._lock = threading.Lock()

    def saw(self, track: dict, now: float) -> None:
        key = str(track.get("icao24") or track.get("uid") or "").strip().lower()
        if track.get("_kind") != "adsb" or not key:
            return
        with self._lock:
            self._tracks[key] = (now, track)
            if _discrete_squawk(track):
                self._by_squawk.setdefault(_discrete_squawk(track), set()).add(key)
            if now - self._aged > self._s.adsb_age_s / 2:
                self._aged = now
                for old in [k for k, (seen, _) in self._tracks.items() if now - seen > self._s.adsb_age_s]:
                    del self._tracks[old]
                self._by_squawk = {code: left for code, keys in self._by_squawk.items() if (left := keys & self._tracks.keys())}

    def find(self, radar: dict, now: float, about: About = About()) -> tuple[dict, str] | None:
        """The ADS-B track of this target and how it was found, or None."""
        if radar.get("_kind") not in NAMED:
            return None
        with self._lock:
            icao = str(radar.get("icao24") or "").strip().lower()
            if icao:                    # the radar read the address itself: that aircraft or none
                seen, track = self._tracks.get(icao, (-math.inf, {}))
                return (track, "icao-exact") if track.get("icao24") and now - seen < self._s.adsb_age_s else None
            code, alt = _discrete_squawk(radar), _altitude_m(radar)
            if not code or alt is None or radar.get("lat_deg") is None or radar.get("lon_deg") is None or is_uav(radar, about):
                return None
            fits = []
            for key in self._by_squawk.get(code, ()):
                seen, other = self._tracks.get(key, (-math.inf, {}))
                if now - seen >= self._s.adsb_age_s or _discrete_squawk(other) != code:      # it may have changed its code while it flew
                    continue
                other_alt = _altitude_m(other)
                lat, lon = _extrapolate_pos(other.get("lat_deg"), other.get("lon_deg"), other.get("speed_ms"), other.get("heading_deg"), now - seen)
                if (other_alt is not None and lat is not None and lon is not None and abs(other_alt - alt) <= self._s.alt_m
                        and _km(radar["lat_deg"], radar["lon_deg"], lat, lon) <= SQUAWK_KM):
                    fits.append(other)
            return (fits[0], "squawk") if len(fits) == 1 else None

    def name(self, radar: dict, now: float, about: About = About()) -> tuple[dict, dict | None, str]:
        """(the track with its names, the ADS-B track they came from or None, how it was found)."""
        found = self.find(radar, now, about)
        if found is None:
            return dict(radar), None, "radar-only"
        adsb, method = found
        if self._s.radar_position:      # the radar gives position and motion, ADS-B the names
            out = {**radar, **{k: adsb[k] for k in self._FIELDS if k in adsb}}
            out.update({k: adsb[k] for k in self._SUPPLEMENT if k in adsb and k not in out})
        else:
            out = {**adsb, **{k: radar[k] for k in self._RADAR_FIELDS if k in radar}, "_kind": radar["_kind"]}
        out["_ts"] = max(radar.get("_ts", 0), adsb.get("_ts", 0))
        out["_src"] = "{} + {}".format(radar.get("_src", "radar"), adsb.get("_src", "adsb"))
        return out, adsb, method


@dataclass
class Report:
    track: dict
    hold: list
    release: list


class TrackMerge:
    """All rules together. report() is the whole interface; the gateway's service calls the parts, since its tracks arrive on several keys."""

    def __init__(self, settings: Settings | None = None, trace_max: int = 0):
        self.settings = settings or Settings()
        self.names = TransponderNames(self.settings)
        self.twins = TwinIndex()
        self.cross = CrossSourceIndex(self.settings, trace_max)

    def duplicates(self, track: dict, about: About, now: float) -> tuple[list, list]:
        """(ids to hold back, [(id, detail)] to draw again) after this track."""
        hold = list(dict.fromkeys(self.twins.observe(track, now, about) + self.cross.observe(track, now, about)))
        return hold, self.cross.drain_released()

    def detail(self, uid: str) -> dict:
        """The track a held copy was merged into, its source, and how far the combined position lies from the kept one."""
        return {**self.cross.describe(uid), **self.cross.fused(uid)}

    def report(self, track: dict, about: About, now: float | None = None) -> Report:
        now = time.time() if now is None else now
        self.names.saw(track, now)
        named = self.names.name(track, now, about)[0]
        return Report(named, *self.duplicates(named, about, now))
