"""Drawings between C2s: a TAK drawing-tool shape and a SitaWare (NVG) drawing both become the same overlay track, each C2 draws the
other's shapes in their own colours, and neither ever reads back what this system itself sent it (the two echo guards)."""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "compose"))

from defusedxml import ElementTree as SafeET  # noqa: E402

from layers.vendors.sitaware import sitaware_layer  # noqa: E402
from layers.vendors.tak import tak_layer  # noqa: E402
from protocols.vendors.random import shapes  # noqa: E402
from protocols.vendors.sitaware import nvg  # noqa: E402
from protocols.vendors.tak import cot  # noqa: E402

NS = "https://tide.act.nato.int/schemas/2012/10/nvg"
RED, HALF_BLUE = -65536, 0x800000FF        # TAK colours: signed ARGB


def event(type_, detail, uid="drawing-1", lat="54.7", lon="25.1"):
    return SafeET.fromstring(
        '<event version="2.0" uid="{}" type="{}" how="h-e" time="2026-12-16T10:00:00Z" start="2026-12-16T10:00:00Z" '
        'stale="2027-12-16T10:00:00Z"><point lat="{}" lon="{}" hae="0" ce="9999999" le="9999999"/><detail>{}</detail></event>'
        .format(uid, type_, lat, lon, detail))


def links(*points):
    return "".join('<link point="{},{},0"/>'.format(lat, lon) for lat, lon in points)


STYLE = '<strokeColor value="{}"/><strokeWeight value="3.0"/><fillColor value="{}"/><contact callsign="Area A"/>'.format(RED, HALF_BLUE)


def test_a_closed_tak_drawing_is_a_polygon_in_its_own_colours():
    shape = cot.drawing(event("u-d-f", links((54, 25), (54, 26), (55, 26), (54, 25)) + STYLE))
    assert shape["geometry"] == {"type": "Polygon", "coordinates": [[[25, 54], [26, 54], [26, 55], [25, 54]]]}
    assert shape["shape_style"] == "overlay" and shape["callsign"] == "Area A" and shape["_ingress"] == "tak_server"
    assert (shape["shape_stroke"], shape["shape_stroke_opacity"]) == ("#FF0000", 1.0)
    assert (shape["shape_fill"], round(shape["shape_fill_opacity"], 2)) == ("#0000FF", 0.5)
    assert shape["shape_stroke_width"] == 3.0 and shape["stale_s"] >= cot.DRAWING_LIFE_S


def test_an_open_drawing_is_a_line_with_no_fill():
    shape = cot.drawing(event("u-d-f", links((54, 25), (54.5, 25.5), (55, 25)) + STYLE))
    assert shape["geometry"]["type"] == "LineString" and len(shape["geometry"]["coordinates"]) == 3
    assert "shape_fill" not in shape


def test_a_rectangle_is_closed_and_a_circle_is_a_ring_of_its_radius():
    rect = cot.drawing(event("u-d-r", links((54, 25), (54, 26), (55, 26), (55, 25))))
    assert rect["geometry"]["type"] == "Polygon" and rect["geometry"]["coordinates"][0][0] == rect["geometry"]["coordinates"][0][-1]
    circle = cot.drawing(event("u-d-c-c", '<shape><ellipse major="1000" minor="1000" angle="0"/></shape>'))
    ring = circle["geometry"]["coordinates"][0]
    assert len(ring) == shapes.RING_SEGMENTS + 1 and ring[0] == ring[-1]
    north = max(p[1] for p in ring)
    assert abs((north - 54.7) * math.pi / 180 * shapes.EARTH_RADIUS_M - 1000) < 5


def test_what_is_not_a_users_drawing_is_left_alone():
    assert cot.drawing(event("a-f-G-U-C", "")) is None                                        # a unit: decode's job
    exported = event("u-d-f", links((54, 25), (54, 26), (55, 26), (54, 25)) + '<efdi role="fabric-export"/>')
    assert cot.drawing(exported) is None                                                      # our own zone or border, read back
    assert cot.drawing(event("u-d-c-c", '<shape><ellipse major="9e9" minor="9e9"/></shape>')) is None
    assert cot.drawing(event("u-d-f", links((54, 25), (95, 25)))) is None                     # one usable point is no line
    assert cot.decode(b'<event version="2.0" uid="x" type="u-d-f"><point lat="1" lon="1"/></event>') == []   # peers: atoms only


def test_a_huge_drawing_is_thinned():
    points = [(54 + i / 10000, 25 + i / 10000) for i in range(2000)]
    shape = cot.drawing(event("u-d-f", links(*points)))
    assert len(shape["geometry"]["coordinates"]) == shapes.MAX_SHAPE_VERTICES


def test_a_tak_delete_names_the_drawing():
    gone = event("t-x-d-d", '<link uid="drawing-1" relation="none" type="u-d-f"/><__forcedelete/>', uid="del-1")
    assert cot.deleted_uid(gone) == "drawing-1" and cot.deleted_uid(event("u-d-f", "")) is None


def test_a_tak_drawing_reaches_sitaware_styled_and_is_not_read_back():
    shape = cot.drawing(event("u-d-f", links((54, 25), (54, 26), (55, 26), (54, 25)) + STYLE))
    _, item = sitaware_layer.track_to_nvg_item(shape, "")
    assert "<polygon" in item and 'style="stroke:#FF0000;stroke-opacity:1.0;stroke-width:3.0;fill:#0000FF;fill-opacity:0.502"' in item
    tracks, counts = nvg.parse_nvg(item.encode(), "sitaware_nvg:hq", shapes=True)   # SitaWare exports it: the urn:efdi: guard drops it
    assert tracks == [] and counts["echo"] == 1


def test_a_sitaware_drawing_reaches_tak_and_is_not_read_back():
    doc = ('<nvg xmlns="{}" version="2.0.2"><circle label="Ring" uri="urn:sw:c1" cx="25.1" cy="54.7" r="500" '
           'style="stroke:#00ff00;fill:#00ff00;fill-opacity:0.3"/><ellipse label="E" uri="urn:sw:e1" cx="25" cy="54" rx="800" '
           'ry="300" rotation="45"/></nvg>').format(NS).encode()
    tracks, counts = nvg.parse_nvg(doc, "sitaware_nvg:hq", shapes=True)
    assert counts["shapes"] == 2 and counts["other_shapes"] == 0
    circle = tracks[0]
    assert circle["geometry"]["type"] == "Polygon" and circle["shape_fill"] == "#00FF00" and circle["shape_fill_opacity"] == 0.3
    xml = tak_layer.track_to_cot(circle, "u-d-f")
    assert 'role="fabric-export"' in xml
    assert cot.drawing(SafeET.fromstring(xml)) is None                                       # TAK sends it back: dropped


def test_sitaware_overlay_style_refuses_bad_values():
    assert sitaware_layer._overlay_css({"shape_style": "overlay", "shape_stroke": "red;x", "shape_fill": "#12345"}) is None
    css = sitaware_layer._overlay_css({"shape_style": "overlay", "shape_stroke": "#00ff00", "shape_stroke_width": 99})
    assert css == "stroke:#00FF00;fill:none"


def test_an_itak_shape_as_it_really_arrives():
    """The message iTAK sent on 2026-12-16 (coordinates moved): 2-part link points, colours 0 for its default black line and no
    fill, and a stale time already past on arrival. It must stay a visible, unfilled triangle that lives until it is deleted."""
    xml = ('<event version="2.0" uid="369BAA1C-0000" type="u-d-f" how="h-e" time="2026-12-16T08:25:25Z" start="2026-12-16T08:25:25Z" '
           'stale="2026-12-16T08:27:25Z"><point lat="50.0" lon="10.0" hae="9999999" ce="9999999" le="9999999"/><detail>'
           '<contact callsign="GolfNovember.CustomShape.768"/><precisionLocation geopointsrc="???" altsrc="???"/>'
           '<link point="50.00059,9.99839"/><link point="50.00045,10.00161"/><link point="49.99941,9.99898"/><link point="50.00059,9.99839"/>'
           '<strokeColor value="0"/><fillColor value="0"/><strokeWeight value="1.0"/><strokeStyle value="solid"/><marti/><remarks/>'
           '<__geofence tracking="false" trigger="Both" monitor="All"/></detail></event>')
    shape = cot.drawing(SafeET.fromstring(xml))
    assert shape["geometry"]["type"] == "Polygon" and len(shape["geometry"]["coordinates"][0]) == 4
    assert (shape["shape_stroke"], shape["shape_stroke_opacity"]) == ("#000000", 1.0) and "shape_fill" not in shape
    assert shape["stale_s"] >= cot.DRAWING_LIFE_S and shape["callsign"] == "GolfNovember.CustomShape.768"
    _, item = sitaware_layer.track_to_nvg_item(shape, "")
    assert 'style="stroke:#000000;stroke-opacity:1.0;stroke-width:1.0;fill:none"' in item
