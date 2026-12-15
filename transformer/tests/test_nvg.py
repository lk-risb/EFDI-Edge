"""The pure NVG protocol: points and shapes become tracks, the echo guard and the DTD refusal hold, and `sniff` recognises NVG only."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "compose"))

from protocols.vendors.sitaware import nvg  # noqa: E402

NS = "https://tide.act.nato.int/schemas/2012/10/nvg"


def doc(*objects: str) -> bytes:
    return ('<nvg xmlns="%s" version="2.0.2">%s</nvg>' % (NS, "".join(objects))).encode()


POINT = '<point label="Alpha" uri="urn:partner:1" symbol="app06:SHAPMF----*****" x="25.1" y="54.7" course="450" speed="10"/>'
POLYGON = '<polygon label="Zone" uri="urn:partner:z" points="25,54 26,54 26,55" style="stroke:#f00;fill:rgba(0,0,255,0.5)"/>'


def test_point_becomes_a_track_with_topic_hints():
    [(record, hints)] = nvg.decode(doc(POINT), "pl-a-b")
    assert (record["uid"], record["callsign"], record["lat_deg"], record["lon_deg"]) == ("pl-a-b:urn:partner:1", "Alpha", 54.7, 25.1)
    assert record["heading_deg"] == 90.0 and record["speed_ms"] == 5.14 and record["_ingress"] == "sitaware_nvg"
    assert hints == {"domain": "air", "affiliation": "hostile", "entity": "aircraft"}


def test_polygon_becomes_an_overlay_track():
    [(record, hints)] = nvg.decode(doc(POLYGON), "x")
    assert record["geometry"]["type"] == "Polygon" and record["shape_stroke"] == "#FF0000" and record["type"] == "nvg_overlay"
    assert hints == {"domain": "land", "affiliation": "unknown", "entity": "overlay"}


def test_what_this_pod_pushed_is_dropped():
    assert nvg.decode(doc(POINT.replace("urn:partner:1", "urn:efdi:EFDI-UID-1")), "x") == []


def test_hostile_or_broken_input_gives_nothing():
    assert nvg.decode(b'<!DOCTYPE x [<!ENTITY a "b">]><nvg xmlns="%s"/>' % NS.encode(), "x") == []
    assert nvg.decode(b"<nvg", "x") == []
    assert nvg.decode(b"", "x") == []


def test_sniff_takes_nvg_only():
    assert nvg.sniff(doc(POINT)) is not None
    assert nvg.sniff(b'<?xml version="1.0"?>\n<nvg version="2.0.2"/>') is not None
    assert nvg.sniff(b'<event version="2.0" uid="a"/>') is None
    assert nvg.sniff(b'{"a": 1}') is None
