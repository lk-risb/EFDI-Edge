"""Each output subscribes to keys by side and kind. A key that two of its patterns match is drawn twice, and whichever comes last decides the colour."""
import re

import pytest

from layers.vendors.sitaware import sitaware_layer
from layers.vendors.tak import tak_layer

SIDES = ("friendly", "hostile", "neutral", "unknown", "civ", "mil")
ENTITIES = ("aircraft", "uav", "missile", "bomb", "unit", "vehicle", "sensor", "hq", "eud", "equipment", "installation", "vessel", "satellite", "overlay")
ORIGINS = ("cot", "neptun", "nvg", "ingest", "radar1/radar", "a/adsb", "sapient/node", "aartos/passive_rf")     # one segment, or two, before the side


def _matches(pattern: str, key: str) -> bool:
    out = "".join({"**": r"(?:[^/]+/)*", "*": r"[^/]+/"}.get(part, re.escape(part) + "/") for part in pattern.split("/"))
    return re.fullmatch(out, key + "/") is not None


@pytest.mark.parametrize("patterns", [tak_layer._TOPIC_COT, sitaware_layer._TOPIC_SIDC], ids=["tak", "sitaware"])
def test_a_track_of_an_unknown_type_is_drawn_once_with_its_own_side(patterns):
    twice = {}
    for domain in ("air", "land", "sea", "space"):
        for origin in ORIGINS:
            for side in SIDES:
                for entity in ENTITIES:
                    key = f"{domain}/{origin}/{side}/{entity}/unknown/some-id/tracks/v1"
                    hits = [p for p in patterns if _matches(p, key)]
                    if len(hits) > 1:
                        twice[key] = hits
    assert twice == {}


@pytest.mark.parametrize("patterns", [tak_layer._TOPIC_COT, sitaware_layer._TOPIC_SIDC], ids=["tak", "sitaware"])
@pytest.mark.parametrize("key", ["air/neptun/unknown/aircraft/unknown/1", "air/r1/radar/unknown/aircraft/unknown/1", "air/cot/unknown/uav/quad/1", "air/a/fused/unknown/aircraft/x/1",
                                 "air/sapient/passive_rf/unknown/uav/unknown/1", "air/stanag_4609/camera/unknown/uav/unknown/1", "air/trackfusion/fused/unknown/aircraft/unknown/1"])
def test_every_unknown_aircraft_is_still_drawn(patterns, key):
    assert [p for p in patterns if _matches(p, key + "/tracks/v1")]
