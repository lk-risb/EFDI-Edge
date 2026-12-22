"""Numbers a decoder may not pass on. Pure."""
from __future__ import annotations

import math


_LAST_TIME = 253402300800                            # the year 10000: datetime ends there


def number(value) -> float | None:
    """`value` as a finite float (a number, or a string holding one), else None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return out if math.isfinite(out) else None


def usable(record: dict) -> bool:
    """Drop every top-level NaN or infinity from the record. False when it states a position that is none: such a record is not published.

    A NaN compares as false with everything, so it slips through limits and merge rules, and PostgreSQL refuses the JSON it is written in."""
    if "_ts" in record and not 0 < (number(record["_ts"]) or 0) < _LAST_TIME:
        del record["_ts"]                            # a reader takes "now" for a missing time; an impossible one stops the drawing
    for key in [k for k, v in record.items() if isinstance(v, float) and not math.isfinite(v)]:
        if key in ("lat_deg", "lon_deg"):
            return False
        del record[key]
    lat, lon = record.get("lat_deg"), record.get("lon_deg")
    if lat == 0 and lon == 0:
        return False                                 # what a device without a fix sends; nobody tracks anything at that point in the Atlantic
    return not (isinstance(lat, (int, float)) and abs(lat) > 90 or isinstance(lon, (int, float)) and abs(lon) > 180)
