"""Drawings between C2s: a TAK drawing-tool shape and a SitaWare (NVG) drawing both become the same overlay track, each C2 draws the
other's shapes in their own colours, and neither ever reads back what this system itself sent it (the two echo guards)."""
import math
from datetime import datetime, timezone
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
    assert css == "stroke:#00FF00;stroke-width:8.0;fill:none"      # an oversized width is clamped, as TAK does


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


def _matches(pattern, key):
    """Zenoh key matching for the C2 topic tables (their ** always follows a /): ** is zero or more chunks, * one chunk."""
    import re
    rx = re.escape(pattern).replace(r"/\*\*", "(?:/[^/]+)*").replace(r"\*", "[^/]+")
    return re.fullmatch(rx, key) is not None


def test_both_c2_outputs_subscribe_the_drawing_topic():
    # the renderers alone were tested once, while neither output subscribed the overlay topic: no drawing crossed (2026-12-16)
    for key in ("land/tak/cot/unknown/overlay/tak_overlay/369baa1c/tracks/v1",
                "land/sitaware-nvg-hq/nvg/unknown/overlay/nvg_overlay/x-urn-sw-z1/tracks/v1"):
        assert [p for p in sitaware_layer._TOPIC_SIDC if _matches(p, key)] == ["land/**/unknown/overlay/**"]
        assert [p for p in tak_layer._TOPIC_COT if _matches(p, key)] == ["land/**/unknown/overlay/**"]
    assert _matches("air/*/unknown/**", "air/x/unknown/aircraft/1/tracks/v1") and not _matches("land/**/unknown/unit/**", "land/x/unknown/overlay/1")
    assert sitaware_layer._TOPIC_STALE_S["land/**/unknown/overlay/**"] > 30          # outlives the 30 s re-send of a TAK drawing


def test_tak_things_are_named_by_what_tak_says_they_are():
    def entity(type_, detail=""):
        return cot.normalize(event(type_, detail))["cot_entity"]
    phone = '<takv device="Pixel" platform="ATAK-CIV"/><__group name="Cyan" role="Team Member"/>'
    assert entity("a-f-G-U-C", phone) == "eud"                                        # a phone, a drone tablet, a WinTAK laptop
    assert entity("a-f-G-U-C", phone.replace("Team Member", "HQ")) == "hq"           # WinTAK at HQ with the HQ role
    assert entity("a-f-G-U-H") == "hq" and entity("a-f-G-E-V-C", phone) == "vehicle"
    assert entity("a-h-G-E-W") == "equipment" and entity("a-n-G-I") == "installation" and entity("a-u-G-U-C-I") == "unit"
    assert entity("a-f-G-E-S") == "sensor" and entity("a-f-A-M-F-Q") == "uav"         # the drone itself is air


def test_every_tak_entity_reaches_both_c2_outputs():
    missing = [(output, side, entity) for side in ("friendly", "hostile", "neutral", "unknown")
               for entity in ("eud", "hq", "vehicle", "sensor", "equipment", "installation", "unit")
               for output, table in (("tak", tak_layer._TOPIC_COT), ("sitaware", sitaware_layer._TOPIC_SIDC))
               if not [p for p in table if _matches(p, "land/tak/cot/{}/{}/x/tracks/v1".format(side, entity))]]
    assert missing == []
    keep = tak_layer._TOPIC_COT["land/**/friendly/eud/**"][0]
    assert keep({"cot_type": "a-f-G-U-C-I"}) == "a-f-G-U-C-I" and keep({"cot_type": "b-m-p\"/>"}) == "a-f-G-U-C"
    assert sitaware_layer._TOPIC_SIDC["land/**/friendly/hq/**"] == "SFGPUH----*****"


def test_a_sitaware_line_exported_as_an_arc_is_a_line():
    # SitaWare 6.22 exported a drawn straight line as this arc (values as seen on 2026-12-16, centre moved)
    doc = ('<nvg xmlns="{}" version="2.0.2"><arc cx="10.0" cy="50.0" rx="300.27" ry="80.73" rotation="184.71" startangle="314.99" '
           'endangle="44.99" label="test" uri="systematic:default:x#y" style="stroke-opacity:1;stroke-width:2;stroke:#ff0000;"/></nvg>'
           ).format(NS).encode()
    tracks, counts = nvg.parse_nvg(doc, "sitaware_nvg:hq", shapes=True)
    assert counts["shapes"] == 1 and counts["other_shapes"] == 0
    line = tracks[0]["geometry"]
    assert line["type"] == "LineString" and tracks[0]["shape_stroke"] == "#FF0000" and "shape_fill" not in tracks[0]
    ends = line["coordinates"][0], line["coordinates"][-1]
    length_m = math.hypot((ends[0][0] - ends[1][0]) * 111320 * math.cos(math.radians(50)), (ends[0][1] - ends[1][1]) * 110540)
    assert 140 < length_m < 170                                            # nearly straight, about 156 m, as SitaWare drew it
    middle = line["coordinates"][len(line["coordinates"]) // 2]
    assert middle[1] < 50.0 and all(p[1] < 50.0 for p in line["coordinates"])   # turned 185 degrees: south of the centre
    assert 'type="u-d-f"' in tak_layer.track_to_cot(tracks[0], "u-d-f")


def test_an_unnamed_sitaware_drawing_is_named_by_its_kind_not_its_internal_id():
    doc = ('<nvg xmlns="{0}" xmlns:dc="http://purl.org/dc/elements/1.1/" version="2.0.2">'
           '<polyline points="10.0,50.0 10.01,50.01" uri="systematic:default:a#b"/>'
           '<polygon points="10.0,50.0 10.01,50.0 10.01,50.01 10.0,50.0" uri="systematic:default:c#d"/>'
           '<polyline points="10.0,50.0 10.02,50.02" uri="systematic:default:e#f"><metadata><dc:title>Route A</dc:title></metadata></polyline>'
           '</nvg>').format(NS).encode()
    tracks, _ = nvg.parse_nvg(doc, "sitaware_nvg:hq", shapes=True)
    assert [t["callsign"] for t in tracks] == ["SitaWare line", "SitaWare area", "Route A"]
    assert tracks[0]["uid"].endswith("systematic:default:a#b")                       # the id stays the uid, so updates and deletes match


def test_a_delete_is_fresh_when_it_arrives():
    # ATAK and iTAK dropped our deletes while their stale time equalled their start (or an older sample's time): a SitaWare drawing
    # deleted there stayed in TAK (2026-12-16). A TAK client's own delete is stale 20 s after it is sent.
    import time as clock
    event = SafeET.fromstring(tak_layer._delete_point_cot("sw-1", 1.0, "u-d-f"))
    parse = lambda v: datetime.strptime(v[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    start, stale = parse(event.get("start")), parse(event.get("stale"))
    assert abs(start - clock.time()) < 5 and 15 <= stale - start <= 30
    assert event.find("detail/__forcedelete") is not None and event.find("detail/link").get("type") == "u-d-f"


def test_sitaware_text_arrow_arcband_and_route_reach_tak():
    # the elements as SitaWare 6.22 exported them on 2026-12-16 (centres moved, ids shortened)
    doc = ('<nvg xmlns="{0}" version="2.0.2">'
           '<text label="text" rotation="0.0" style="font-color:#333333;font-size:100.0m;" uri="sw:t1" x="10.0" y="50.0"><content>Hold here</content></text>'
           '<arcband cx="10.0" cy="50.0" endangle="247.4" label="arch" maxr="84.3" minr="42.2" startangle="207.4" '
           'style="stroke-opacity:1;stroke-width:2;fill:#bbbbbb;stroke:#ff0000;fill-opacity:0.5;" uri="sw:b1"/>'
           '<arrow label="arrow" leg-type="great-circle" points="10.0,50.0 10.01,50.005 10.02,50.0" style="stroke:#ff0000;" uri="sw:a1" width="66.3"/>'
           '<composite><polyline label="route" points="10.0,50.0 10.03,50.01" style="stroke:#ff0000;" uri="sw:r1"/>'
           '<point label="Start" style="stroke:#00cc00" uri="sw:s" x="10.0" y="50.0"/><point label="End" uri="sw:e" x="10.03" y="50.01"/></composite>'
           '</nvg>').format(NS).encode()
    tracks, counts = nvg.parse_nvg(doc, "sitaware_nvg:hq", shapes=True)
    by = {t["uid"].split(":")[-1]: t for t in tracks}
    assert counts["other_shapes"] == 0 and sorted(by) == ["a1", "b1", "r1", "t1"]          # the route's Start/End points are not markers
    text_cot = tak_layer.track_to_cot(by["t1"], "a-u-G-U-C")
    assert by["t1"]["callsign"] == "Hold here" and 'type="b-m-p-s-m"' in text_cot
    assert 'iconsetpath="COT_MAPPING_SPOTMAP/b-m-p-s-m/LABEL"' in text_cot                    # the words only, no icon
    band = by["b1"]["geometry"]
    assert band["type"] == "Polygon" and band["coordinates"][0][0] == band["coordinates"][0][-1]
    lats = [p[1] for p in band["coordinates"][0]]
    assert all(lat < 50.0 for lat in lats)                                                  # 207 to 247 degrees: south-west of the centre
    assert by["a1"]["geometry"]["type"] == "LineString" and by["r1"]["callsign"] == "route"
    assert shapes.band_ring(10.0, 50.0, 0, 100, 0, 90)[0] != [10.0, 50.0] and shapes.band_ring(10.0, 50.0, 50, 40, 0, 90) is None


def test_a_sitaware_corridor_is_its_outline_at_its_width():
    doc = ('<nvg xmlns="{0}" version="2.0.2"><corridor label="corridor" leg-type="great-circle" points="10.0,50.0 10.01,50.0 10.01,50.01" '
           'style="stroke-opacity:1;stroke-width:2;fill:#bbbbbb;stroke:#ff0000;fill-opacity:0.5;" uri="sw:c1" width="60.0"/></nvg>').format(NS).encode()
    tracks, counts = nvg.parse_nvg(doc, "sitaware_nvg:hq", shapes=True)
    assert counts["shapes"] == 1 and counts["other_shapes"] == 0
    ring = tracks[0]["geometry"]["coordinates"][0]
    assert tracks[0]["geometry"]["type"] == "Polygon" and ring[0] == ring[-1] and len(ring) == 7
    across_m = abs(ring[0][1] - ring[-2][1]) * 111195                       # at the start, the two sides are 60 m apart north-south
    assert 58 < across_m < 62
    assert shapes.corridor_ring([[10.0, 50.0]], 60) is None and shapes.corridor_ring([[10.0, 50.0], [10.01, 50.0]], -5) is None


def test_a_sitaware_tactical_graphic_is_a_line_through_its_points_in_its_affiliation_colour():
    # SitaWare 6.22 exported a Fix this way on 2026-12-16 (centre moved)
    doc = ('<nvg xmlns="{0}" version="2.0.2"><multipoint label="fix" modifiers="X:0.0;" points="10.0,50.0 10.02,50.0" '
           'symbol="app06:100325000034110000000000000000" uri="sw:f1"/>'
           '<multipoint points="10.0,50.0 10.02,50.0" symbol="2525b:GHGPGLB---****X" uri="sw:f2"/></nvg>').format(NS).encode()
    tracks, counts = nvg.parse_nvg(doc, "sitaware_nvg:hq", shapes=True)
    assert counts["shapes"] == 2 and counts["other_shapes"] == 0
    fix, hostile = tracks
    assert fix["callsign"] == "fix" and fix["geometry"]["type"] == "LineString" and fix["shape_stroke"] == "#0080FF"
    assert hostile["shape_stroke"] == "#FF0000" and hostile["callsign"] == "SitaWare line"
    assert 'type="u-d-f"' in tak_layer.track_to_cot(fix, "u-d-f")


def test_sitaware_tactical_graphics_as_exported_cross_named_and_coloured():
    # the forms SitaWare 6.22 exported on 2026-12-16 (centres moved): an unnamed area whose label is only its symbol code, a named area,
    # a Coordinating Point, an Air Corridor
    doc = ('<nvg xmlns="{0}" version="2.0.2">'
           '<polygon label="app06:100325000024080100000000000000" points="10.0,50.0 10.01,50.0 10.01,50.01 10.0,50.0" '
           'symbol="app06:100325000024080100000000000000" uri="sw:a1"/>'
           '<polygon label="field" points="10.0,50.0 10.01,50.0 10.01,50.01 10.0,50.0" symbol="app06:100325000012040000000000000000" uri="sw:a2"/>'
           '<point label="app06:100325000016030000000000000000" symbol="app06:100325000016030000000000000000" uri="sw:p1" x="10.0" y="50.0"/>'
           '<corridor label="air" points="10.0,50.0 10.02,50.0" symbol="app06:100325000017010000000000000000" uri="sw:c1" width="97.0"/>'
           '</nvg>').format(NS).encode()
    tracks, counts = nvg.parse_nvg(doc, "sitaware_nvg:hq", shapes=True)
    by = {t["uid"].split(":")[-1]: t for t in tracks}
    assert counts["other_shapes"] == 0 and counts["bad"] == 0
    assert by["a1"]["callsign"] == "Area Target" and by["a2"]["callsign"] == "field"            # its standard name, never the code
    assert by["a1"]["shape_stroke"] == by["c1"]["shape_stroke"] == "#0080FF"                   # friendly: blue
    assert by["a1"]["shape_stroke_width"] == 1.0                                               # SitaWare draws graphics thin
    axis = nvg.parse_nvg(('<nvg xmlns="{0}"><arrow label="axis" points="10,50 10.01,50" uri="sw:x1" width="86"/></nvg>')
                         .format(NS).encode(), "sitaware_nvg:hq", shapes=True)[0][0]
    assert axis["shape_stroke"] == "#0080FF"                                                  # no style, no symbol: SitaWare's blue
    drawn = nvg.parse_nvg(('<nvg xmlns="{0}"><polyline points="10,50 10.01,50" style="stroke:#ff0000;stroke-width:2" uri="sw:d1"/></nvg>')
                          .format(NS).encode(), "sitaware_nvg:hq", shapes=True)[0][0]
    assert drawn["shape_stroke_width"] == 2.0                                                  # a drawing keeps its own width
    point = by["p1"]
    assert point["type"] == "nvg_mark" and point["callsign"] == "Target Reference Point" and not point["sidc"]
    cot = tak_layer.track_to_cot(point, "a-f-G-U-C")
    assert 'type="b-m-p-s-m"' in cot                                                           # a mark, not a friendly unit
    blue = tak_layer._argb(0xFF, 0x0080FF)
    assert point["shape_stroke"] == "#0080FF"                                                  # a dot in its affiliation colour,
    assert 'iconsetpath="COT_MAPPING_SPOTMAP/b-m-p-s-m/{}"'.format(blue) in cot                # not iTAK's default yellow spot
    assert '<color argb="{}"'.format(blue) in cot
    unit = nvg.parse_nvg(('<nvg xmlns="{0}"><point label="1 Coy" symbol="2525b:SFGPUCI----D---" uri="sw:u1" x="10" y="50"/></nvg>')
                         .format(NS).encode(), "sitaware_nvg:hq", shapes=True)[0][0]
    assert unit.get("type") != "nvg_mark" and unit["sidc"] == "SFGPUCI----D---"                # a unit stays a unit
