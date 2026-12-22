"""What the C2 layers add to a radar's status so a map can show it. The ASTERIX decoder hands on only what the radar sent (a north marker once per
rotation, the rotation period, optionally sector crossings); everything here is display, computed by the layer that draws:

* the beam angle between two markers: (now - time of the last north marker) / rotation period, re-synchronised by a sector crossing. No rotation
  period from the radar, no beam: none is assumed. The beam stops after three rotations without a marker (the radar is silent);
* how long the radar has been heard (`online_since`) and, for a radar on a moving platform, speed and course from successive positions;
* the last full status, so a layer can keep the site marker on the map while the radar is silent (the marker would otherwise expire).

Used by tak_layer (marker, coverage ring, beam pushed as CoT) and sitaware_layer (marker lifetime, beam drawn at the moment SitaWare fetches)."""

from __future__ import annotations

import math
import os
import threading
import time

from protocols.vendors.random import finite

SILENT_ROTATIONS = 3          # no north marker for this many rotations: the beam is not drawn
# How long a radar that stopped reporting stays on the map as a site marker. One setting for every C2 layer: TAK stops repeating the
# marker after it, SitaWare gives the marker this lifetime. A mobile radar that went quiet is not drawn where it used to be for days.
SILENT_HOLD_S = float(os.environ.get("RADAR_SILENT_HOLD_S", "600") or 600)


def radar_key(status: dict) -> str:
    return "{}-{}".format(status.get("sac", 0), status.get("sic", 0) if status.get("sic") is not None else 0)


class RadarMarkers:
    def __init__(self, clock=time.time) -> None:
        self._clock, self._lock, self._radars = clock, threading.Lock(), {}

    def update(self, status: dict) -> dict:
        """Take one status from the fabric; returns it with the display fields added (a copy)."""
        now = self._clock()
        try:
            stamp = float(status.get("_ts") or now)
        except (TypeError, ValueError):
            stamp = now
        key, out = radar_key(status), dict(status)
        with self._lock:
            entry = self._radars.setdefault(key, {"first": now})
            entry["heard"] = now
            try:
                if float(status.get("rotation_s") or 0) > 0:
                    entry["rotation_s"] = float(status["rotation_s"])
            except (TypeError, ValueError):
                pass
            kind = status.get("msg_type")
            if kind in (None, "north_marker"):
                entry["north_ts"] = stamp
            elif kind == "sector_crossing" and entry.get("rotation_s"):
                try:
                    entry["north_ts"] = stamp - float(status.get("sector_deg") or 0.0) / 360.0 * entry["rotation_s"]
                except (TypeError, ValueError):
                    pass
            out["online_since"] = entry["first"]
            lat, lon = finite.number(status.get("lat_deg")), finite.number(status.get("lon_deg"))
            if lat is not None and lon is not None:
                previous = entry.get("position")
                if previous and 0 < now - previous[0] < 3600:
                    north = (lat - previous[1]) * 111320.0
                    east = ((lon - previous[2] + 180) % 360 - 180) * 111320.0 * math.cos(math.radians(lat))   # the short way round
                    distance = math.hypot(north, east)
                    out["speed_ms"] = round(distance / (now - previous[0]), 2)
                    if distance > 1.0:
                        out["heading_deg"] = round((math.degrees(math.atan2(east, north)) + 360) % 360, 1)
                entry["position"] = (now, lat, lon)
                if kind in (None, "north_marker"):
                    entry["status"], entry["sent"] = out, now      # the marker itself: what a keepalive repeats
            elif kind in (None, "north_marker"):
                entry.pop("status", None)                           # the radar is no longer shown: nothing to keep alive or sweep
        return out

    def forget(self, status: dict) -> None:
        """The site is no longer shown: nothing to keep alive or sweep."""
        with self._lock:
            self._radars.pop(radar_key(status), None)

    def forget_where(self, matches) -> None:
        """Forget every radar whose last shown status `matches`: a delete may name it by uid only."""
        with self._lock:
            for key in [k for k, entry in self._radars.items() if entry.get("status") and matches(entry["status"])]:
                del self._radars[key]

    def azimuth(self, key: str, now: float | None = None) -> float | None:
        """Where the beam points now, in degrees from north; None when it cannot be known (no period, no marker, radar silent)."""
        now = self._clock() if now is None else now
        with self._lock:
            entry = self._radars.get(key) or {}
            rotation, north = entry.get("rotation_s"), entry.get("north_ts")
        if not rotation or north is None or now - north > rotation * SILENT_ROTATIONS or now < north:
            return None
        return round((now - north) / rotation * 360.0 % 360.0, 1)

    def beams(self, now: float | None = None) -> list[tuple[dict, float, float]]:
        """(status, beam angle, rotation period) for every shown radar with a range and a beam to draw."""
        now = self._clock() if now is None else now
        with self._lock:
            shown = [(key, dict(entry["status"]), entry.get("rotation_s")) for key, entry in self._radars.items()
                     if entry.get("status") and entry["status"].get("radar_range_m")]
        out = []
        for key, status, rotation in shown:
            angle = self.azimuth(key, now)
            if angle is not None:
                out.append((status, angle, rotation))
        return out

    def due(self, every_s: float, now: float | None = None) -> list[dict]:
        """The markers not sent for `every_s` seconds: a layer sends them again so a silent radar's site stays on the map."""
        now = self._clock() if now is None else now
        out = []
        with self._lock:
            for entry in self._radars.values():
                if entry.get("status") and now - entry.get("sent", 0) >= every_s and now - entry.get("heard", 0) <= SILENT_HOLD_S:
                    entry["sent"] = now
                    out.append(dict(entry["status"], _ts=now))
        return out
