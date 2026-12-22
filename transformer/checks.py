"""translator/checks.py: the checks a route can name (`stages` in its .route.json), for a repo with no gateway fusion (EFDI-Edge, EFDI-Allies).
Identical in all three repos. EFDI-Gateway's fabric uses its fusion filters for twin/echo/ghost/own_force (on by default, a gateway's choice) and this
file for the rest. Here the partner chooses: TRANSLATOR_CHECKS=twin,ghost switches the duplicate checks on; the default hides nothing."""

from __future__ import annotations

import math
import os
import re
import threading
import time

from translator.fusion.track_merge import _twin_facts, _twins_differ


def own_force_track_system() -> str:
    """The source system of this pod's force tracks (nffi_layer.py): "EFDI-" and the pod's namespace, cut to the 30 characters NFFI takes."""
    from translator import fabric                       # the pod's namespace: PARTNER_NAMESPACE, else the topic root
    tag = re.sub(r"[^A-Z0-9]+", "-", (os.environ.get("PARTNER_NAMESPACE", "").strip("/") or fabric.TOPIC_ROOT).upper()).strip("-")
    return ("EFDI-" + tag).rstrip("-")[:30] if tag else "EFDI"


def is_own_force_track(track: dict) -> bool:
    """True for a decoded track that this pod itself sent to SitaWare (its own system and subsystem TAK) and SitaWare sends back; another
    pod's tracks, or any other system's, are kept."""
    return (str(track.get("source_system") or "").upper(), str(track.get("source_subsystem") or "").upper()) == (own_force_track_system(), "TAK")


# --- Duplicate and ghost checks a partner can switch on (copies of EFDI-Gateway's TwinFilter and GhostFilter logic) ---

class TwinFilter:
    """Drop a second record for the same aircraft that has no ICAO address: a record without icao24 whose callsign equals that of an ICAO-keyed
    record seen in the last WINDOW_S seconds within RADIUS_KM is that aircraft's twin."""

    WINDOW_S = 180.0
    RADIUS_KM = 50.0

    def __init__(self):
        self._seen: dict = {}
        self._lock = threading.Lock()

    def is_twin(self, record: dict, now: float | None = None) -> bool:
        callsign = str(record.get("callsign") or "").strip().upper()
        lat, lon = record.get("lat_deg"), record.get("lon_deg")
        if len(callsign) < 3 or lat is None or lon is None:
            return False
        now = time.time() if now is None else now
        with self._lock:
            if record.get("icao24"):
                self._seen[callsign] = (lat, lon, now, _twin_facts(record))
                if len(self._seen) > 20000:
                    self._seen = {c: v for c, v in self._seen.items() if now - v[2] <= self.WINDOW_S}
                return False
            seen = self._seen.get(callsign)
        if not seen or now - seen[2] > self.WINDOW_S or _twins_differ(_twin_facts(record), seen[3]):
            return False
        km2 = ((lat - seen[0]) * 111.0) ** 2 + ((lon - seen[1]) * 111.0 * max(0.1, math.cos(math.radians(lat)))) ** 2
        return km2 <= self.RADIUS_KM ** 2


class GhostFilter:
    """A bit-flip copy (at most MAX_BITS bits different) of an ICAO address already seen with the same callsign or registration."""

    MAX_BITS = 2
    WINDOW_S = 600.0

    def __init__(self, window_s: float = WINDOW_S):
        self._window = window_s
        self._seen: dict = {}
        self._pruned = 0.0
        self._lock = threading.Lock()

    def is_ghost(self, icao24: str, callsign: str, now: float | None = None, registration: str | None = None) -> bool:
        keys = [prefix + value for prefix, value in (("C:", (callsign or "").strip().upper()), ("R:", (registration or "").strip().upper())) if value]
        if not keys or not icao24:
            return False
        try:
            address = int(icao24, 16)
        except ValueError:
            return False
        now = time.time() if now is None else now
        ghost = False
        with self._lock:
            known_by_key = {k: {a: t for a, t in self._seen.get(k, {}).items() if now - t <= self._window} for k in keys}
            for known in known_by_key.values():
                if address not in known and any(bin(address ^ other).count("1") <= self.MAX_BITS for other in known):
                    ghost = True
            for key, known in known_by_key.items():
                if address in known or not ghost:
                    known[address] = now
                self._seen[key] = known
            if len(self._seen) > 20000 and now - self._pruned > 60:
                self._pruned = now
                self._seen = {c: v for c, v in self._seen.items() if v and now - max(v.values()) <= self._window}
        return ghost


def enabled_checks() -> set:
    """What a partner accepts: TRANSLATOR_CHECKS=twin,ghost switches those duplicate checks on. Default none: a check that hides a record is the
    partner's own choice, because a hidden real target is worse than a duplicate marker."""
    return {name.strip() for name in os.environ.get("TRANSLATOR_CHECKS", "").replace(";", ",").split(",") if name.strip()}


def make_stages(names, root: str, session, subscribe) -> tuple[dict, list]:
    """The checks a route can name (only those named are built). `twin` and `ghost` act only when TRANSLATOR_CHECKS lists them (otherwise they pass
    every record). `echo` (a partner's copy of this pod's own sensors) needs the pod's own track memory, which a lone translator does not have:
    listing it in TRANSLATOR_CHECKS is refused at start rather than silently ignored. A name nobody knows is refused too."""
    chosen = enabled_checks()
    if "echo" in chosen:
        raise ValueError("TRANSLATOR_CHECKS names `echo`: this repo has no memory of the pod's own tracks (EFDI-Gateway's EchoFilter); remove it")
    unknown = chosen - {"twin", "ghost"}
    if unknown:
        raise ValueError("TRANSLATOR_CHECKS names unknown checks: {}".format(", ".join(sorted(unknown))))
    stages = {}
    active_only = os.environ.get("CAP_ACTIVE_ONLY", "1") not in {"0", "false", "no"}
    twins, ghosts = TwinFilter(), GhostFilter()
    for name in names:
        if name == "own_force":
            stages[name] = is_own_force_track           # a TAK user of this pod that SitaWare sends back
        elif name == "twin":
            stages[name] = twins.is_twin if "twin" in chosen else (lambda record: False)
        elif name == "ghost":
            stages[name] = (lambda r: bool(r.get("icao24")) and ghosts.is_ghost(r["icao24"], r.get("callsign"), registration=r.get("registration"))) if "ghost" in chosen else (lambda record: False)
        elif name == "echo":
            stages[name] = lambda record: False
        elif name == "cap_inactive":                    # an alert that is no longer active is not published
            stages[name] = lambda record: active_only and not record.get("cap_active")
        else:
            raise ValueError("this repo has no check named {}".format(name))
    return stages, []


def _radar_site(record: dict, hints: dict):
    """Keep a radar's position on this host and use it: a status that reports a site is remembered (hint `site`), a polar plot is placed from
    the remembered site or the route's fallback (hints `locate`, `default_site`), and a plot nobody can place is dropped (`position_required`).
    The store is protocols/vendors/random/radar_privacy.py: a file on this host, never a key."""
    from protocols.vendors.random import radar_privacy
    site = hints.pop("site", None)
    if site:
        radar_privacy.record_site(*site)
    locate, default = hints.pop("locate", None), hints.pop("default_site", None)
    if locate and ("lat_deg" not in record or "lon_deg" not in record):
        known = radar_privacy.site_for(record.get("sac", 0), record.get("sic", 0))
        if known is None and default and None not in default:
            known = default
        if known is not None:
            locate(record, known)
    if hints.pop("position_required", False) and ("lat_deg" not in record or "lon_deg" not in record):
        return None
    return record, hints


def _radar_privacy(record: dict, hints: dict):
    """Withhold what gives a radar's position away, unless the operator lists that radar as shown on C2 (radar_privacy's visibility file; a
    missing file means hidden). A track loses its range/azimuth fields and its raw view; a status loses its position and goes out as JSON
    only (the typed views need a position)."""
    from protocols.vendors.random import radar_privacy
    kind = hints.pop("privacy", None)
    if not kind:
        return record, hints
    shown = radar_privacy.show_on_c2(*hints.pop("privacy_radar", (record.get("sac"), record.get("sic"))))
    if kind == "status":
        if not shown:
            hints["json_only"] = True
        return radar_privacy.public_status(record, shown), hints
    if not shown and "native" in hints:
        hints["native"] = None
    return radar_privacy.public_track(record, shown), hints


def _sensor_privacy(record: dict, hints: dict):
    """A JSON record that is a sensor's own position (hint `privacy: site`, set by the protocol from the record's type/role) is dropped unless the operator
    lists its source as shown (radar_privacy `sources`; hidden by default). Targets the sensor reports are untouched."""
    from protocols.vendors.random import radar_privacy
    kind = hints.pop("privacy", None)
    if kind == "health":                             # a sensor's health is for everyone, where it stands is not
        shown = radar_privacy.show_source("sensor_health") or radar_privacy.show_source(str(record.get("sensor_id")))
        if not shown:
            hints["json_only"] = True
            record = {k: v for k, v in radar_privacy.public_status(record, False).items() if k != "alt_m"}
        return record, hints
    if kind != "site":
        return record, hints
    names = [str(record.get("_src", "")).rsplit(":", 1)[-1]]
    if record.get("mqtt_topic"):
        names.append("mqtt:" + str(record["mqtt_topic"]).split("/")[0])      # an MQTT feed can be listed as a whole ("mqtt") or by its first topic segment
    return (record, hints) if any(radar_privacy.show_source(n) for n in names) else None


def make_transforms(names, root: str, session) -> dict:
    """The transforms a route can name: `radar_site`, `radar_privacy` and `sensor_privacy` (above). The same code in every repo: whether a radar is shown is
    the operator's list on that host, and the default is hidden. A name nobody knows is refused."""
    known = {"radar_site": _radar_site, "radar_privacy": _radar_privacy, "sensor_privacy": _sensor_privacy}
    for name in names:
        if name not in known:
            raise ValueError("this repo has no transform named {}".format(name))
    return {name: known[name] for name in names}
