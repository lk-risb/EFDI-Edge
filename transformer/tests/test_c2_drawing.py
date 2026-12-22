"""How a track is drawn in the two C2 systems: the same rules for TAK (CoT) and SitaWare (NVG)."""
import json
import re
import time
import xml.etree.ElementTree as ET

import pytest

from layers.vendors.sitaware import sitaware_layer as S
from layers.vendors.tak import radar_marker
from layers.vendors.tak import tak_layer as T
from protocols.vendors.random import finite, identity, shapes
from protocols.vendors.tak import cot, cot_json
from translator import engine
from translator.c2 import first_match, key_matches
from translator.c2.sitaware import NvgSink
from translator.c2.tak import TakSink

NVG = "{%s}" % S.NVG_NS
RING = [[25.0, 54.0], [26.0, 54.0], [26.0, 55.0], [25.0, 54.0]]
POLYGON = {"type": "Polygon", "coordinates": [RING]}


def track(**extra):
    return dict({"lat_deg": 54.7, "lon_deg": 25.3, "_ts": time.time(), "_src": "x", "uid": "u1"}, **extra)


class Sender:
    def __init__(self):
        self.out = []

    def send(self, xml):
        self.out.append(xml)

    def close(self):
        pass


@pytest.fixture
def tak():
    return TakSink([("127.0.0.1", 1)], sender=Sender())


@pytest.fixture
def nvg_sink():
    sink = NvgSink(port=0, allow_anonymous=True)
    yield sink
    sink.close()


def cot_event(key, record):
    """The CoT element a key and record give through the layer's own table, or None."""
    pattern = first_match(T._TOPIC_COT, key)
    if pattern is None:
        return None
    kind, stale = T._TOPIC_COT[pattern]
    events = T.shape_cots(record, kind(record) if callable(kind) else kind, stale_s=T._track_stale_s(record, stale))
    return ET.fromstring(events[0].encode()) if events else None


def nvg_item(key, record):
    """(SIDC, NVG root) of a key and record, or (SIDC, None)."""
    sidc = S._resolve_sidc(S._TOPIC_SIDC[first_match(S._TOPIC_SIDC, key)], record)
    item = S.track_to_nvg_item(record, sidc)
    return sidc, None if item is None else ET.fromstring(item[1].encode())


def nvg_of(record, sidc="SFGPU-----*****"):
    item = S.track_to_nvg_item(record, sidc)
    return None if item is None else ET.fromstring(item[1].encode())


def tags(root):
    return [child.tag[len(NVG):] for child in root]


def cot_of(record, kind="a-n-G"):
    events = T.shape_cots(record, kind)
    return ET.fromstring(events[0].encode()) if events else None


def links(event):
    return [link.get("point") for link in event.find("detail").findall("link") if link.get("point")]


def lifetime(event):
    from datetime import datetime
    return (datetime.fromisoformat(event.get("stale").replace("Z", "+00:00"))
            - datetime.fromisoformat(event.get("start").replace("Z", "+00:00"))).total_seconds()


# --- a ground station or surface vehicle: only civil ADS-B with no stated side ---

SIDED = [("air/x/adsb/hostile/aircraft", {"callsign": "XXAPP"}), ("air/x/adsb/hostile/aircraft", {"emitter_category_str": "C1"}),
         ("air/x/adsb/mil/aircraft", {"callsign": "TWR"}), ("air/x/adsb/mil/aircraft", {"emitter_category_str": "C2"}),
         ("land/tak/cot/friendly/eud", {"callsign": "OPS", "_ingress": "tak_server"}), ("land/x/y/hostile/unit", {"callsign": "FIRE"}),
         ("air/x/adsb/civ/aircraft", {"callsign": "OPS", "affiliation": "hostile"}), ("sea/x/ais/civ/vessel", {"callsign": "CTR"})]


@pytest.mark.parametrize("key,extra", SIDED)
def test_a_sided_or_non_aircraft_track_is_never_redrawn_as_a_ground_contact(tak, key, extra):
    record = track(**extra)
    if record.get("_ingress") != "tak_server":
        tak.offer(key, dict(record))
        kind = ET.fromstring(tak.sender.out[0].encode()).get("type")
        assert kind not in ("a-n-G-E-S-R", "a-n-G-E-V"), kind
    sidc, _ = nvg_item(key, record)
    assert sidc not in ("SNGPESR---*****", "SNGPEV----*****"), sidc


@pytest.mark.parametrize("key,extra,cot_type,sidc", [
    ("air/x/adsb/civ/aircraft", {"callsign": "OPS"}, "a-n-G-E-S-R", "SNGPESR---*****"),
    ("air/x/adsb/civ/aircraft", {"callsign": "XXTWR", "icao24": "4ca7b1"}, "a-n-G-E-S-R", "SNGPESR---*****"),
    ("air/x/adsb/civ/aircraft", {"emitter_category_str": "C1"}, "a-n-G-E-V", "SNGPEV----*****"),
    ("air/x/radar/unknown/aircraft", {"icao24": "4ca7b1", "emitter_category_str": "C2"}, "a-n-G-E-V", "SNGPEV----*****"),
])
def test_a_civil_adsb_ground_contact_is_drawn_as_one_in_both(tak, key, extra, cot_type, sidc):
    record = track(**extra)
    tak.offer(key, dict(record))
    assert ET.fromstring(tak.sender.out[0].encode()).get("type") == cot_type
    assert nvg_item(key, record)[0] == sidc


def test_cot_type_for_gives_type_and_lifetime():
    kind, stale = T._TOPIC_COT["air/**/civ/aircraft/**"]
    assert T.cot_type_for(track(), kind, stale) == ("a-n-A-C-F", stale)
    assert T.cot_type_for(track(callsign="GND"), kind, stale) == ("a-n-G-E-S-R", T.LAND_STALE_S)
    assert T.cot_type_for(track(callsign="GND", stale_s=900), "a-h-G-U-C", 120) == ("a-h-G-U-C", 900)


# --- every key a publisher can build reaches both tables, once ---

# Messages: nothing to put on a map.
POSITIONLESS = {"air/s/fpps/civ/miniplan": "CAT-032 flight plan", "air/s/madap/civ/flightplan": "CAT-150 flight plan",
                "land/s/radar/neutral/video": "CAT-240 radar video", "land/s/sdps/neutral/message": "CAT-061 session control",
                "air/s/madap/neutral/message": "CAT-151 to 153 plan server", "land/s/rap/neutral/message": "CAT-204 orders",
                "air/s/aeronautical/neutral/message": "CAT-237 NOTAM", "land/s/surveillance/neutral/prediction": "CAT-238 predictions",
                "land/s/runway/neutral/debris": "CAT-239 debris alert", "land/s/station_control/neutral/message": "CAT-253 station control"}
SIDES = ("friendly", "hostile", "neutral", "unknown")


def publisher_keys():
    for route in engine.load_routes().values():
        specs = [route["output"]] if "output" in route else [o["key"] for o in (route.get("outputs") or {}).values() if o and "key" in o]
        for template in specs:
            if "{" not in template.replace("{root}", "").replace("{source}", "").replace("{affil}", "").replace("{sensor_id}", ""):
                for affil in ("friendly", "neutral") if "{affil}" in template else ("",):
                    yield template.format(root="", source="s", affil=affil, sensor_id="s").strip("/")
    for side in SIDES:
        for entity in ("aircraft", "uav"):                                    # CoT, SAPIENT, AARTOS
            yield "air/sapient/radar/{}/{}".format(side, entity)
        for entity in ("unit", "vehicle", "person", "sensor", "eud", "hq", "equipment", "installation"):   # CoT, SAPIENT, AARTOS
            yield "land/tak/cot/{}/{}".format(side, entity)
        yield "sea/tak/cot/{}/vessel".format(side)
        yield "space/tak/cot/{}/satellite".format(side)
        for domain in ("air", "land", "sea", "space"):                        # generic JSON: entity `unit`
            yield "{}/ingest/{}/unit".format(domain, side)
        for domain, entity in (("air", "aircraft"), ("sea", "vessel"), ("land", "unit")):     # Link 16
            yield "{}/stanag_5516/c2/{}/{}".format(domain, side, entity)
    yield "air/ingest/civ/aircraft"                                           # generic JSON with an ICAO address
    yield "air/stanag_5516/c2/unknown"
    yield "land/nvg/unknown/overlay"
    for domain in ("air", "land", "sea", "space"):
        yield "{}/nato/c2/friendly/unit".format(domain)


def test_every_published_key_is_drawn_once_by_both_tables():
    wrong = []
    for key in sorted(set(publisher_keys())):
        full = key + "/type/id/tracks/v1"
        cot_hits = [p for p in T._TOPIC_COT if key_matches(p, full)]
        if key_matches("land/*/radar/*/radar/**", full):
            cot_hits.append("radar status subscription")
        sidc_hits = [p for p in S._TOPIC_SIDC if key_matches(p, full)]
        expected = 0 if key in POSITIONLESS else 1
        if (len(cot_hits), len(sidc_hits)) != (expected, expected):
            wrong.append((key, cot_hits, sidc_hits))
    assert wrong == []


@pytest.mark.parametrize("key,cot_side,sidc_side", [
    ("air/x/y/neutral/uav", "a-n-A", "SNAP"), ("land/sapient/radar/friendly/person", "a-f-G", "SFGP"),
    ("land/sapient/radar/hostile/person", "a-h-G", "SHGP"), ("land/sapient/radar/neutral/person", "a-n-G", "SNGP"),
    ("air/ingest/hostile/unit", "a-h-A", "SHAP"), ("sea/ingest/hostile/unit", "a-h-S", "SHSP"), ("sea/ingest/unknown/unit", "a-u-S", "SUSP"),
    ("space/ingest/hostile/unit", "a-h-P", "SHPP")])
def test_a_side_is_kept_on_the_keys_added(key, cot_side, sidc_side):
    key += "/t/id/tracks/v1"
    assert cot_event(key, track()).get("type").startswith(cot_side)
    assert nvg_item(key, track())[0].startswith(sidc_side)


# --- what the word in a CoT event may decide ---

def cot_record(cot_type, detail='<contact callsign="Bob"/>'):
    xml = ('<event uid="A-1" type="{}" time="2026-01-01T00:00:00Z" stale="2030-01-01T00:00:00Z"><point lat="54.7" lon="25.3" hae="100" '
           'ce="7" le="9"/><detail>{}</detail></event>').format(cot_type, detail)
    return cot.decode(xml.encode(), "t")


@pytest.mark.parametrize("cot_type,entity", [("a-u-G-U-C", "unit"), ("a-f-G-U-C", "unit"), ("a-h-A-C-F", "aircraft")])
def test_free_text_does_not_name_the_entity(cot_type, entity):
    detail = ('<contact callsign="vehicle UAV sensor"/><remarks>enemy vehicle seen, sensor nearby, no UAV here</remarks>'
              '<link parent_callsign="UAV sensor vehicle" relation="p-p"/><creator callsign="vehicle sensor UAV"/>'
              '<uid Droid="vehicle sensor UAV"/>')
    [(record, _)] = cot_record(cot_type, detail)
    assert record["cot_entity"] == entity


def test_a_structured_detail_still_names_the_entity():
    assert cot_record("a-f-G-U-C", '<vehicle type="truck"/>')[0][0]["cot_entity"] == "vehicle"


@pytest.mark.parametrize("cot_type,domain", [("a-h-U-S", "sea"), ("a-f-F-X", "land"), ("a-f-X", "land"), ("a-f-A", "air"), ("a-f", "air")])
def test_a_battle_dimension_is_never_turned_into_air(cot_type, domain):
    assert cot_record(cot_type)[0][0]["cot_domain"] == domain


@pytest.mark.parametrize("cot_type", ["a-u-G-E-V-A-T", "a-f-G-U-C-I", "a-h-G-U-C-A", "a-n-G-U-C-I", "a-u-G-E-S-E", "a-n-G-E-S-E",
                                      "a-u-G-U-C-F"])
def test_the_subtype_of_a_relayed_marker_is_kept(cot_type):
    [(record, hints)] = cot_record(cot_type)
    key = "{domain}/tak/cot/{affiliation}/{entity}/t/id/tracks/v1".format(**hints)
    assert cot_event(key, record).get("type") == cot_type


# --- text that cannot be written ---

@pytest.mark.parametrize("field,value", [("callsign", "A\ud800B"), ("callsign", "A\x01B"), ("uid", "A\ud800B"), ("remarks", "A\ud800B")])
def test_a_forbidden_character_costs_the_character_not_the_track(field, value):
    record = track(**{field: value})
    assert cot_of(record, "a-f-G") is not None and nvg_of(record) is not None
    clean = identity.normalize(dict(record))
    assert clean[field] == "AB"
    assert T._uid(record) == T._uid({"uid": clean["uid"], "_delete": True})


@pytest.mark.parametrize("callsign", ["A\ud800B", "A\x01B"])
def test_the_json_envelope_keeps_a_track_with_a_bad_character(callsign):
    xml = ('<event version="2.0" uid="a" type="a-f-G"><point lat="1" lon="2" hae="0" ce="1" le="1"/>'
           '<detail><contact callsign="{}"/></detail></event>').format(callsign)
    body = cot_json.envelope(xml, "s", 1, "t")
    assert body is not None
    [(record, _)] = cot_json.decode(body)
    assert record["callsign"] == "AB"


def test_the_json_envelope_says_whether_the_track_is_synthetic():
    xml = T.track_to_cot(track(), "a-f-G")
    assert json.loads(cot_json.envelope(xml, "s", 1, "t"))["synthetic"] is False
    assert json.loads(cot_json.envelope(xml, "s", 1, "t", synthetic=True))["synthetic"] is True
    [(record, _)] = cot_json.decode(cot_json.envelope(xml.replace('role="fabric-export"', ""), "s", 1, "t", synthetic=True))
    assert record["simulated"] is True


def test_position_accuracy_from_cot_goes_back_out():
    [(record, _)] = cot_record("a-f-G")
    point = cot_of(record, "a-f-G").find("point")
    assert (point.get("ce"), point.get("le")) == ("7.0", "9.0")


# --- classification reaches SitaWare ---

@pytest.mark.parametrize("markings,expected", [(["SECRET", "UNCLASSIFIED"], "SECRET"), (["NATO RESTRICTED", "NATO SECRET"], "NATO SECRET"),
                                               (["ATOMAL"], "ATOMAL"), (["SECRET", "ATOMAL"], "SECRET ATOMAL"), ([None], None)])
def test_the_feed_carries_the_highest_classification(markings, expected):
    cache = S.NVGFeedCache(120, 10)
    for number, marking in enumerate(markings):
        cache.upsert(track(uid="c%d" % number, **({"classification": marking} if marking else {})), "SFGPU-----*****")
    assert ET.fromstring(cache.document()[0]).get("classification") == expected


# --- shapes ---

@pytest.mark.parametrize("kind,stroke", [("a-u-A", T._argb(0xFF, 0xFFD700)), ("a-n-G-E-S", T._argb(0xFF, 0x00A400))])
def test_a_neutral_or_unknown_area_without_a_colour_is_a_drawn_shape_in_both(kind, stroke):
    event = cot_of(track(geometry=POLYGON), kind)
    assert event.get("type") == "u-d-f" and len(links(event)) == len(RING) and event.find("detail/shape") is None
    assert event.find("detail/strokeColor").get("value") == str(stroke)
    assert "polygon" in tags(nvg_of(track(geometry=POLYGON)))


BAD_SHAPES = [{"type": "Polygon", "coordinates": []}, {"type": "Polygon", "coordinates": [[]]},
              {"type": "Polygon", "coordinates": [[[float("nan"), 54], [500, 54]]]}, {"type": "LineString", "coordinates": []},
              {"type": "LineString", "coordinates": [[25, 54], [float("nan"), 999]]}]


@pytest.mark.parametrize("geometry", BAD_SHAPES)
@pytest.mark.parametrize("extra", [{}, {"shape_color": "red"}, {"shape_style": "overlay"}])
def test_an_unusable_geometry_leaves_a_marker_in_both(geometry, extra):
    event = cot_of(track(geometry=geometry, **extra), "a-h-G")
    assert event.get("type") == "a-h-G" and links(event) == []
    assert tags(nvg_of(track(geometry=geometry, **extra))) == ["point"]


@pytest.mark.parametrize("style", ["trail", "overlay"])
def test_a_bad_vertex_is_dropped_from_a_line(style):
    geometry = {"type": "LineString", "coordinates": [[25, 54], [float("nan"), 999], [999, 54], ["x", 1], [26, 55]]}
    assert links(cot_of(track(geometry=geometry, shape_style=style))) == ["54.0,25.0,9999999.0", "55.0,26.0,9999999.0"]


def test_a_bad_vertex_is_dropped_from_a_coloured_ring():
    geometry = {"type": "Polygon", "coordinates": [RING[:2] + [[float("nan"), 999]] + RING[2:]]}
    assert len(links(cot_of(track(geometry=geometry, shape_color="red")))) == len(RING)


def test_without_geometry_the_marker_stays_but_a_border_adds_none(monkeypatch):
    monkeypatch.setenv("NVG_GEOMETRY_ENABLE", "0")
    assert tags(nvg_of(track(geometry=POLYGON, shape_color="red"))) == ["point"]
    for style in ("border", "trail"):
        assert nvg_of(track(geometry={"type": "LineString", "coordinates": RING}, shape_style=style, shape_color="red")) is None


def test_a_circle_is_a_plain_circle_in_both():
    record = track(geometry={"type": "Circle", "center": [25.3, 54.7], "radius_km": 5}, radius_km=5)
    event = cot_of(record)
    assert event.get("type") == "u-d-f" and len(links(event)) == shapes.RING_SEGMENTS + 1 and event.find("detail/sensor") is None
    assert "circle" in tags(nvg_of(record))


def test_a_radius_alone_is_a_circle_in_both():
    record = track(radius_km=5)
    assert cot_of(record).find("detail/sensor").get("range") == "5000"
    root = nvg_of(record)
    assert tags(root) == ["point", "circle"] and root.find(NVG + "circle").get("r") == "5000.0"


# --- both C2s decide alike ---

@pytest.mark.parametrize("extra,cot_type,sidc", [
    ({"aartos_category": "Drone"}, "a-u-A-M-F-Q", "SUAPMFQ---*****"),
    ({"icao24": "4ca7b1", "aircraft_type": "H60"}, "a-n-A-C-H", "SNAPCH----*****"),
])
def test_unknown_air_is_the_same_kind_in_both(extra, cot_type, sidc):
    key = "air/x/radar/unknown/aircraft/t/id/tracks/v1"
    assert cot_event(key, track(**extra)).get("type") == cot_type
    assert nvg_item(key, track(**extra))[0] == sidc


@pytest.mark.parametrize("fields,metres", [
    ({"geo_alt_m": 0, "alt_m": 500}, 0.0), ({"mode_c_alt_ft": 10000}, 3048.0), ({"baro_alt_m": 100, "alt_m": 500}, 100.0),
    ({"geo_alt_m": float("nan"), "alt_m": "abc", "alt_ft": "1000"}, 304.8), ({"alt_km": 400}, 400000.0), ({}, None),
])
def test_one_altitude_for_both(fields, metres):
    point = cot_of(track(**fields), "a-f-A").find("point")
    item = nvg_of(track(**fields)).find(NVG + "point")
    assert point.get("hae") == str(9999999.0 if metres is None else metres)
    assert item.get("z") == (None if metres is None else str(metres))


@pytest.mark.parametrize("key,seconds", [
    ("sea/x/ais/civ/vessel", 300), ("land/x/acoustic/neutral/sensor", 240), ("space/x/y/civ/satellite", 300),
    ("env/weather/station/x/forecast", 7200), ("air/x/adsb/civ/aircraft", 120), ("land/x/c2/friendly/unit", 120),
])
def test_one_lifetime_for_both(tak, nvg_sink, key, seconds):
    key += "/t/id/tracks/v1"
    tak.offer(key, track())
    nvg_sink.offer(key, track())
    assert lifetime(ET.fromstring(tak.sender.out[0].encode())) == seconds
    assert [stale for _, _, stale in nvg_sink.cache._items.values()] == [seconds]


def test_a_publishers_lifetime_is_the_same_for_both(tak, nvg_sink):
    key = "land/x/y/unknown/unit/t/id/tracks/v1"
    tak.offer(key, track(stale_s=9000))
    nvg_sink.offer(key, track(stale_s=9000))
    assert lifetime(ET.fromstring(tak.sender.out[0].encode())) == 9000
    assert [stale for _, _, stale in nvg_sink.cache._items.values()] == [9000]


@pytest.mark.parametrize("age,side", [(5, "h"), (120, "u"), (4000, "n"), (None, "n")])
def test_an_acoustic_sensor_has_the_alert_side_in_both(age, side):
    record = track(**({"last_detection_ts": time.time() - age} if age is not None else {}))
    key = "land/x/acoustic/neutral/sensor/t/id/tracks/v1"
    assert cot_event(key, record).get("type") == "a-{}-G-E-S".format(side)
    assert nvg_item(key, record)[0] == "S{}GPES----*****".format(side.upper())


def overlay(**style):
    return track(geometry=POLYGON, shape_style="overlay", **style)


def test_a_fill_alone_is_drawn_with_the_same_opacity_in_both():
    record = overlay(shape_fill="#FF0000")
    assert cot_of(record).find("detail/fillColor").get("value") == str(T._argb(51, 0xFF0000))
    assert nvg_of(record).find(NVG + "polygon").get("style") == "fill:#FF0000;fill-opacity:0.2"


@pytest.mark.parametrize("width,drawn", [(20, "8.0"), (0.5, "1.0"), (3, "3.0")])
def test_an_overlay_width_is_clamped_in_both(width, drawn):
    record = overlay(shape_stroke="#00FF00", shape_stroke_width=width, shape_stroke_opacity=7)
    assert cot_of(record).find("detail/strokeWeight").get("value") == drawn
    style = nvg_of(record).find(NVG + "polygon").get("style")
    assert "stroke-width:{}".format(drawn) in style and "stroke-opacity:1.0" in style


# --- odd values cost the value, not the track ---

@pytest.mark.parametrize("extra", [
    {"nav_status": None, "mmsi": "277000001"}, {"radius_km": None}, {"radius_km": float("inf")}, {"radius_km": "x"},
    {"lat_deg": "54.7", "lon_deg": "25.3"}, {"cog_deg": "90", "heading_deg": "80"}, {"callsign": 123}, {"callsign": 123, "_ingress": "cot"},
    {"alt_m": "abc"}, {"alt_m": float("inf")}, {"_ts": float("nan")}, {"_ts": "abc"}, {"speed_ms": "5"}, {"last_detection_ts": "x"},
    {"registration": 5, "aircraft_type": 737}, {"sensor_type": "acoustic", "last_detection_ts": "x"},
])
@pytest.mark.parametrize("key", ["sea/x/y/civ/vessel", "air/x/y/civ/aircraft", "land/x/y/hostile/unit", "land/x/y/neutral/sensor"])
def test_a_value_of_the_wrong_type_does_not_lose_the_track(key, extra):
    key += "/t/id/tracks/v1"
    assert cot_event(key, track(**extra)) is not None
    assert nvg_item(key, track(**extra))[1] is not None


@pytest.mark.parametrize("value,number", [(5, 5.0), ("5.5", 5.5), (None, None), (True, None), ("x", None), ("nan", None), (float("inf"), None)])
def test_one_finite_number_rule(value, number):
    assert finite.number(value) == number


# --- the date line ---

def test_nothing_leaves_the_longitude_range():
    _, lon = T._extrapolate_pos(0, 179.999, 300, 90, 10)
    assert -180 <= lon <= -179.9
    ring = shapes.ellipse_ring(179.999, 0, 1000, 1000)
    assert all(-180 <= p[0] <= 180 for p in ring) and abs(shapes.centre(ring)[0]) > 179.9
    clock = [1000.0]
    markers = radar_marker.RadarMarkers(lambda: clock[0])
    markers.update({"sac": 1, "sic": 1, "lat_deg": 0.0, "lon_deg": 179.9999})
    clock[0] += 10
    moved = markers.update({"sac": 1, "sic": 1, "lat_deg": "0.0", "lon_deg": "-179.9999"})
    assert moved["speed_ms"] < 5 and moved["heading_deg"] == 90.0


# --- a radar site that is deleted ---

@pytest.mark.parametrize("tombstone", [{"sac": 1, "sic": 2}, {}])
def test_a_deleted_radar_is_retracted_and_not_sent_again(tak, tombstone):
    key = "land/x/radar/friendly/radar/t/id/tracks/v1"
    status = track(sensor_type="radar", sac=1, sic=2, uid="r1", sensor_id="CAT34-1-2", radar_range_m=1000, rotation_s=4)
    tak.offer(key, dict(status))
    tak.sender.out.clear()
    tak.offer(key, dict({"uid": "r1", "_delete": True}, **tombstone))
    assert [ET.fromstring(x.encode()).get("type") for x in tak.sender.out] == ["t-x-d-d"]
    assert tak.radar.due(0) == [] and tak.radar.beams() == []


def test_a_character_no_xml_can_carry_is_dropped_wherever_it_sits():
    record = track(also_reported_by=["A\ud800"], link_tech=["B\x01"], icao24="4ca7b1")
    assert cot_of(record, "a-f-A") is not None and nvg_of(record) is not None


@pytest.mark.parametrize("sided", ["a-h-A-M-F", "a-f-G-U-C"])
@pytest.mark.parametrize("geometry", [POLYGON, {"type": "Circle", "center": [25.3, 54.7], "radius_km": 5}])
def test_a_sided_target_keeps_its_symbol_whatever_area_it_carries(sided, geometry):
    assert cot_of(track(geometry=geometry), sided).get("type") == sided
    sidc = "SHAPMF----*****" if "-h-" in sided else "SFGPU-----*****"
    assert tags(nvg_of(track(geometry=geometry), sidc)) == ["point", "polygon" if geometry is POLYGON else "circle"]


@pytest.mark.parametrize("affiliation", ["suspect", "assumed_friend", "neutral", "joker", "friendly"])
def test_any_stated_side_stops_the_ground_contact_rule(affiliation):
    assert T.ground_contact(track(callsign="TWR", affiliation=affiliation)) is None


def every_field_the_layers_read():
    names = set()
    for module in (T, S):
        with open(module.__file__, encoding="utf-8") as handle:
            names.update(re.findall(r'track\.get\(\s*"(\w+)"', handle.read()))
    return sorted(names - {"lat_deg", "lon_deg", "_delete"})


@pytest.mark.parametrize("value", ["x", None, float("inf"), 5, [], {}, True])
def test_no_field_of_the_wrong_type_loses_a_track(value):
    lost = []
    for name in every_field_the_layers_read():
        for extra in ({}, {"sensor_type": "radar"}, {"sensor_type": "acoustic"}, {"_src": "meteo-lt"}, {"geometry": POLYGON, "shape_style": "overlay"}):
            record = track(**dict(extra, **{name: value}))
            for key, cot_type in (("air/x/y/civ/aircraft", "a-n-A-C-F"), ("sea/x/y/civ/vessel", "a-n-S-X-L"),
                                  ("land/x/y/unknown/unit", "a-u-G"), ("space/x/y/civ/satellite", "a-f-P")):
                try:
                    if not T.shape_cots(record, cot_type) or nvg_item(key + "/t/i/tracks/v1", record)[1] is None:
                        lost.append((name, cot_type, extra.get("sensor_type")))
                except Exception as exc:  # noqa: BLE001
                    lost.append((name, cot_type, type(exc).__name__))
    assert sorted({(n, c) for n, _, c in lost}) == []
