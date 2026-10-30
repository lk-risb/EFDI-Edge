"""Where a radar stands is not published unless the operator says so for that radar.

A monoradar report is measured from the radar (range and azimuth); turning it into latitude and longitude needs the radar's own
position, from CAT-034 I034/120 or from configuration. That position, and the range/azimuth kept next to the resulting
latitude/longitude, would let anyone who receives the track work out where the radar is. C2 data travels where the gateway cannot
follow it, so the gateway keeps the site to itself:

* the CAT-034 translator writes each radar's position to `sites.json` (a file on this host, never a Zenoh topic) and the
  CAT-048 translator reads it from there;
* what is published (status and tracks) loses every field that gives the site away, unless `visibility.json` — written by the
  admin console, off by default — lists that radar (SAC-SIC) as visible on C2.

Both files live in `${POD_STATE_DIR}/integrations/radar/`.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time

SITES_FILE = "sites.json"
VISIBILITY_FILE = "visibility.json"

# Status fields that give the site away or are derived from it. The beam is part of the radar marker: it is published only when
# the marker is. The rotation period and the health fields stay.
SITE_STATUS_FIELDS = (
    "lat_deg", "lon_deg", "site_lat", "site_lon", "speed_ms", "heading_deg",
    "radar_range_m", "radar_range_source",
    "coverage_rho_start_nm", "coverage_rho_end_nm", "coverage_az_start_deg", "coverage_az_end_deg",
    "sweep_azimuth_deg",
)
# Track fields measured from the radar; next to latitude/longitude they give the site away.
TRACK_POLAR_FIELDS = (
    "range_nm", "range_m", "azimuth_deg", "rho_nm", "theta_deg", "x_nm", "y_nm", "cart_x_nm", "cart_y_nm", "cart_x_m", "cart_y_m",
    "window_rho_start_nm", "window_rho_end_nm", "window_theta_start_deg", "window_theta_end_deg",
)

_CACHE_S = 5.0
_lock = threading.Lock()
_cache: dict[str, tuple[float, float, dict]] = {}     # file name -> (read at, mtime, content)


def radar_dir() -> str:
    return os.path.join(os.environ.get("POD_STATE_DIR") or "/tmp", "integrations", "radar")


def sensor_key(sac, sic) -> str:
    return "{}-{}".format(sac, sic)


def _load(name: str) -> dict:
    path = os.path.join(radar_dir(), name)
    now = time.time()
    with _lock:
        hit = _cache.get(name)
        if hit and now - hit[0] < _CACHE_S:
            return hit[2]
        try:
            mtime = os.stat(path).st_mtime
            if hit and hit[1] == mtime:
                _cache[name] = (now, mtime, hit[2])
                return hit[2]
            with open(path, encoding="utf-8") as handle:
                content = json.load(handle)
            if not isinstance(content, dict):
                content = {}
        except (OSError, ValueError):
            mtime, content = 0.0, {}
        _cache[name] = (now, mtime, content)
        return content


def record_site(sac, sic, lat: float, lon: float) -> None:
    """Remember a radar's position on this host (atomic write, only when it changed)."""
    key = sensor_key(sac, sic)
    sites = dict(_load(SITES_FILE))
    if sites.get(key) == [lat, lon]:
        return
    sites[key] = [lat, lon]
    os.makedirs(radar_dir(), exist_ok=True)
    handle, tmp = tempfile.mkstemp(dir=radar_dir(), prefix=".sites-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(sites, out)
        os.chmod(tmp, 0o600)
        os.replace(tmp, os.path.join(radar_dir(), SITES_FILE))
    except OSError:
        if os.path.exists(tmp):
            os.unlink(tmp)
        return
    with _lock:
        _cache.pop(SITES_FILE, None)


def site_for(sac, sic) -> tuple[float, float] | None:
    value = _load(SITES_FILE).get(sensor_key(sac, sic))
    if isinstance(value, list) and len(value) == 2:
        try:
            return float(value[0]), float(value[1])
        except (TypeError, ValueError):
            return None
    return None


def show_on_c2(sac, sic) -> bool:
    """True only when the admin console lists this radar as visible on C2; anything missing or unreadable means hidden."""
    sensors = _load(VISIBILITY_FILE).get("sensors")
    return isinstance(sensors, dict) and sensors.get(sensor_key(sac, sic)) is True


def public_status(status: dict, show: bool) -> dict:
    return status if show else {k: v for k, v in status.items() if k not in SITE_STATUS_FIELDS}


def public_track(track: dict, show: bool) -> dict:
    return track if show else {k: v for k, v in track.items() if k not in TRACK_POLAR_FIELDS}
