"""A radar track number is a small, reused counter (12 bits in most ASTERIX categories), so one number is many different targets over a day.

`stamp(track)` gives a track that is known ONLY by such a number a generation: when the number comes back after a long gap, or from a place the old target
could not have reached, it is a new target and gets a new identity (`track_generation`, and a `uid` ending `-g<n>`). The uid is `<sac>-<sic>-<number>` (+ `-g<n>`): the radar's own SAC/SIC is part of the identity, because the
same number from two radars (or two systems) is two targets and used to share one key. A track whose SAC/SIC is unknown keeps its old identity until it is recycled.
Tracks with a stronger identity (registration, ICAO24, MMSI, uid) are never touched.
Idea from Open Billie's `trackGeneration`; the thresholds are ours.
"""

from __future__ import annotations

import math
import threading
import time

GAP_S = 60.0              # a radar updates a track every few seconds; this long without one and the number is free again
MAX_SPEED_MS = 1000.0     # a jump that needs more than this (about Mach 3) between two reports of one number is a different target
MAX_ENTRIES = 50000

_STRONG = ("registration", "icao24", "mmsi", "uid")
_LOCK = threading.Lock()
_STATE: dict[tuple, list] = {}      # key -> [last time, lat, lon, generation]


def _distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dy = (lat2 - lat1) * 111_320.0
    dx = (lon2 - lon1) * 111_320.0 * math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot(dx, dy)


def _key(track: dict) -> tuple | None:
    number = track.get("track_num")
    if number in (None, ""):
        number = track.get("radar_id")
    if number in (None, "") or any(track.get(f) not in (None, "", 0) for f in _STRONG):
        return None
    return (track.get("sac"), track.get("sic"), str(number))


def stamp(track: dict, now: float | None = None) -> dict:
    """Set `track_generation` (and `uid` from generation 1 on) on a track known only by a radar number; returns the same dict."""
    key = _key(track)
    lat, lon = track.get("lat_deg"), track.get("lon_deg")
    if key is None or lat is None or lon is None:
        return track
    t = float(now if now is not None else track.get("_ts") or time.time())
    with _LOCK:
        entry = _STATE.get(key)
        if entry is None:
            generation = 0
        else:
            dt = t - entry[0]
            if dt < 0:
                generation = entry[3]                                    # an old report arriving late: same target, state untouched
                track["track_generation"] = generation
                return _name(track, key, generation)
            moved = _distance_m(entry[1], entry[2], lat, lon)
            recycled = dt > GAP_S or (dt > 0 and moved / dt > MAX_SPEED_MS) or (dt == 0 and moved > 1000)
            generation = entry[3] + 1 if recycled else entry[3]
        _STATE[key] = [t, lat, lon, generation]
        if len(_STATE) > MAX_ENTRIES:
            for old in sorted(_STATE, key=lambda k: _STATE[k][0])[: MAX_ENTRIES // 10]:
                del _STATE[old]
    track["track_generation"] = generation
    return _name(track, key, generation)


def _name(track: dict, key: tuple, generation: int) -> dict:
    if generation == 0 and (key[0] is None or key[1] is None):
        return track                                                     # no radar identity to put in front of the number: leave it as it was
    uid = "{}-{}-{}".format(key[0] if key[0] is not None else "x", key[1] if key[1] is not None else "x", key[2])
    track["uid"] = uid + ("-g{}".format(generation) if generation else "")
    return track
