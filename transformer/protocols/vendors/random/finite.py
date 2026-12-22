"""Numbers a decoder may not pass on. Pure."""
from __future__ import annotations

import math


def usable(record: dict) -> bool:
    """Drop every top-level NaN or infinity from the record. False when it states a position that is none: such a record is not published.

    A NaN compares as false with everything, so it slips through limits and merge rules, and PostgreSQL refuses the JSON it is written in."""
    for key in [k for k, v in record.items() if isinstance(v, float) and not math.isfinite(v)]:
        if key in ("lat_deg", "lon_deg"):
            return False
        del record[key]
    lat, lon = record.get("lat_deg"), record.get("lon_deg")
    if lat == 0 and lon == 0:
        return False                                 # what a device without a fix sends; nobody tracks anything at that point in the Atlantic
    return not (isinstance(lat, (int, float)) and abs(lat) > 90 or isinstance(lon, (int, float)) and abs(lon) > 180)
