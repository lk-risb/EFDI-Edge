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
        ring.append([round(lon + math.degrees(east / (EARTH_RADIUS_M * cos_lat)), 6),
                     round(lat + math.degrees(north / EARTH_RADIUS_M), 6)])
    ring.append(ring[0])
    return ring


def centre(points: list) -> list:
    """The mean of a ring's vertices (its repeated closing point left out) or a line's middle vertex: where the shape's anchor sits."""
    if len(points) > 2 and points[0] == points[-1]:
        body = points[:-1]
        return [round(sum(p[0] for p in body) / len(body), 6), round(sum(p[1] for p in body) / len(body), 6)]
    return points[len(points) // 2]
