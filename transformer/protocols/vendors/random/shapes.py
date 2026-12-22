"""Drawn shapes as plain geometry. Pure: no I/O.

Every C2 draws a polygon ring and a line, but not every one draws a circle or an ellipse (TAK's own drawing-tool polygon is what WinTAK
draws reliably), so a circle, ellipse or rectangle from one C2 travels as a closed ring and arrives in every other C2 as the same outline.
"""
from __future__ import annotations

import math

EARTH_RADIUS_M = 6371008.8
RING_SEGMENTS = 48                 # a circle as 48 sides: round on a map at any zoom a drawing is looked at
MAX_SHAPE_VERTICES = 500           # a drawing from another C2 is untrusted input: a ring or line is capped, evenly thinned
MAX_RADIUS_M = 2_000_000.0         # a "circle" wider than this is a typo or a hostile value, not a drawing


def valid_point(lon, lat) -> bool:
    return (isinstance(lon, (int, float)) and isinstance(lat, (int, float)) and math.isfinite(lon) and math.isfinite(lat)
            and -180 <= lon <= 180 and -90 <= lat <= 90)


def wrap_lon(lon: float) -> float:
    """A longitude past the date line, brought back into -180..180; one already inside is returned as it is."""
    return lon if -180 <= lon <= 180 else (lon + 180) % 360 - 180


def thin(points: list) -> list:
    """At most MAX_SHAPE_VERTICES points, first and last kept."""
    if len(points) <= MAX_SHAPE_VERTICES:
        return points
    step = (len(points) - 1) / (MAX_SHAPE_VERTICES - 1)
    return [points[round(i * step)] for i in range(MAX_SHAPE_VERTICES)]


def ellipse_ring(lon: float, lat: float, semi_major_m: float, semi_minor_m: float, rotation_deg: float = 0.0,
                 segments: int = RING_SEGMENTS) -> list | None:
    """Closed [lon, lat] ring of an ellipse around a centre; the major axis points `rotation_deg` clockwise from north.
    None when the centre or a radius is not usable. Flat-earth offsets: exact enough for anything drawn on a tactical map."""
    try:
        a, b, rot = float(semi_major_m), float(semi_minor_m), math.radians(float(rotation_deg or 0.0))
    except (TypeError, ValueError):
        return None
    if not valid_point(lon, lat) or not all(math.isfinite(v) for v in (a, b, rot)) or not 0 < a <= MAX_RADIUS_M or not 0 < b <= MAX_RADIUS_M:
        return None
    cos_lat = max(math.cos(math.radians(lat)), 1e-6)
    ring = []
    for i in range(segments):
        t = 2 * math.pi * i / segments
        along, across = a * math.cos(t), b * math.sin(t)          # along the major axis, then across it
        north = along * math.cos(rot) - across * math.sin(rot)
        east = along * math.sin(rot) + across * math.cos(rot)
        ring.append([round(wrap_lon(lon + math.degrees(east / (EARTH_RADIUS_M * cos_lat))), 6),
                     round(lat + math.degrees(north / EARTH_RADIUS_M), 6)])
    ring.append(ring[0])
    return ring


def ellipse_arc(lon: float, lat: float, rx_m: float, ry_m: float, rotation_deg: float, start_deg: float, end_deg: float) -> list | None:
    """Open [lon, lat] line along an NVG arc: the part of the ellipse (rx across, ry along north) from start_deg clockwise to end_deg, angles
    true bearings from north, the whole shape turned rotation_deg clockwise. SitaWare 6.22 exports a drawn line as such an arc (2026-12-16:
    rx 300, ry 81, 315 to 45 degrees drew a nearly straight line of about 160 m). None when a value is not usable."""
    try:
        a, b, rot, start, end = (float(v) for v in (rx_m, ry_m, rotation_deg or 0.0, start_deg, end_deg))
    except (TypeError, ValueError):
        return None
    if not valid_point(lon, lat) or not all(math.isfinite(v) for v in (a, b, rot, start, end)) or not 0 < a <= MAX_RADIUS_M or not 0 < b <= MAX_RADIUS_M:
        return None
    span = (end - start) % 360 or 360.0
    steps = max(2, math.ceil(span / 7.5))
    cos_lat = max(math.cos(math.radians(lat)), 1e-6)
    line = []
    for i in range(steps + 1):
        t = math.radians(start + span * i / steps)
        r = a * b / math.hypot(b * math.sin(t), a * math.cos(t))          # the ellipse's distance at that bearing
        bearing = t + math.radians(rot)
        line.append([round(wrap_lon(lon + math.degrees(r * math.sin(bearing) / (EARTH_RADIUS_M * cos_lat))), 6),
                     round(lat + math.degrees(r * math.cos(bearing) / EARTH_RADIUS_M), 6)])
    return line


def band_ring(lon: float, lat: float, inner_m: float, outer_m: float, start_deg: float, end_deg: float) -> list | None:
    """Closed [lon, lat] ring of an NVG arcband: the sector between two radii from start_deg clockwise to end_deg (true bearings); a band
    with no inner radius is a pie slice from the centre. None when a value is not usable."""
    outer = ellipse_arc(lon, lat, outer_m, outer_m, 0.0, start_deg, end_deg)
    try:
        inner_r = float(inner_m or 0.0)
    except (TypeError, ValueError):
        return None
    if outer is None or not math.isfinite(inner_r) or inner_r < 0 or inner_r >= float(outer_m):
        return None
    inner = ellipse_arc(lon, lat, inner_r, inner_r, 0.0, start_deg, end_deg) if inner_r > 0 else [[round(lon, 6), round(lat, 6)]]
    if inner is None:
        return None
    ring = outer + list(reversed(inner))
    return ring + [ring[0]]


def corridor_ring(points: list, width_m: float) -> list | None:
    """Closed [lon, lat] outline of an NVG corridor: its centre line ([lon, lat] points) widened by width_m in total, half on each side, the
    corners mitred (a miter capped at twice the half width, so a sharp turn does not spike). None when a value is not usable."""
    try:
        half = float(width_m) / 2
    except (TypeError, ValueError):
        return None
    if not math.isfinite(half) or not 0 < half <= MAX_RADIUS_M or len(points) < 2 or not all(valid_point(*p[:2]) for p in points):
        return None
    lon0, lat0 = points[0][0], points[0][1]
    k_lat = math.radians(1) * EARTH_RADIUS_M
    k_lon = k_lat * max(math.cos(math.radians(lat0)), 1e-6)
    xy = [((p[0] - lon0) * k_lon, (p[1] - lat0) * k_lat) for p in points]
    xy = [q for i, q in enumerate(xy) if i == 0 or q != xy[i - 1]]
    if len(xy) < 2:
        return None

    def normal(a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        return (-dy / length, dx / length)

    left, right = [], []
    for i, (x, y) in enumerate(xy):
        n1 = normal(xy[i - 1], xy[i]) if i > 0 else None
        n2 = normal(xy[i], xy[i + 1]) if i < len(xy) - 1 else None
        nx, ny = n1 if n2 is None else n2 if n1 is None else (n1[0] + n2[0], n1[1] + n2[1])
        length = math.hypot(nx, ny) or 1.0
        nx, ny = nx / length, ny / length
        cos_half = (nx * (n1 or n2)[0] + ny * (n1 or n2)[1]) or 1.0
        reach = min(half / max(cos_half, 1e-6), 2 * half)
        left.append((x + nx * reach, y + ny * reach))
        right.append((x - nx * reach, y - ny * reach))
    ring = [[round(lon0 + x / k_lon, 6), round(lat0 + y / k_lat, 6)] for x, y in left + list(reversed(right))]
    return ring + [ring[0]]


def centre(points: list) -> list:
    """The mean of a ring's vertices (its repeated closing point left out) or a line's middle vertex: where the shape's anchor sits."""
    if len(points) > 2 and points[0] == points[-1]:
        body = points[:-1]
        lons = [p[0] for p in body]
        if max(lons) - min(lons) > 180:                    # across the date line: average on one side of it
            lons = [x + 360 if x < 0 else x for x in lons]
        return [round(wrap_lon(sum(lons) / len(body)), 6), round(sum(p[1] for p in body) / len(body), 6)]
    return points[len(points) // 2]
