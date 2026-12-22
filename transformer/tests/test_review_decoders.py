"""Failures found by the review of 2026-12-22 in the protocol decoders (ASTERIX: test_cat_spec_fields.py). Each test failed before the fix."""

import json
import time

import pytest

from protocols.vendors.aartos import aartos_json
from protocols.vendors.nffi import nffi
from protocols.vendors.random import cap, finite, generic_json, geojson, mission_route, mqtt_json, radar_privacy, sensor_health
from protocols.vendors.sapient import flex335
from protocols.vendors.sitaware import nvg
from protocols.vendors.stanag import stanag
from protocols.vendors.tak import cot
from translator import checks


def ingest(payload, origin="feed-a"):
    return generic_json.decode(json.dumps(payload).encode(), origin)


# ---- AARTOS: two drones are two markers, one drone with a new trackID is one

@pytest.fixture
def aartos(monkeypatch):
    monkeypatch.setattr(aartos_json, "_identities", {})
    monkeypatch.setattr(aartos_json, "tracking_to_track", lambda tracking, ts: dict(tracking["track"], _ts=ts))
    monkeypatch.setattr(aartos_json, "hints_for_track", lambda track: {"domain": "air", "affiliation": track["side"], "entity": "uav", "event": "track"})

    def run(t, *drones):
        trackings = [{"trackID": n, "track": {"lat_deg": lat, "lon_deg": lon, "side": side}} for n, lat, lon, side in drones]
        return [r for r, _ in aartos_json.decode(json.dumps({"startTime": t, "data": {"trackings": trackings}}).encode(), "h1")]
    return run


def test_aartos_two_drones_at_once_are_two_markers(aartos):
    out = aartos(100.0, (1, 54.70, 25.30, "hostile"), (2, 54.71, 25.31, "friendly"))
    assert len({r["uid"] for r in out}) == 2


def test_aartos_a_new_track_id_keeps_the_marker_of_the_nearest_drone(aartos):
    first = {r["side"]: r["uid"] for r in aartos(100.0, (1, 54.70, 25.30, "hostile"), (2, 54.80, 25.50, "friendly"))}
    second = {r["side"]: r["uid"] for r in aartos(101.0, (8, 54.8001, 25.5001, "friendly"), (7, 54.7001, 25.3001, "hostile"))}
    assert second == first
    far = aartos(102.0, (9, 55.9, 27.0, "hostile"))              # too far away to be either of them
    assert far[0]["uid"] not in first.values()


def test_aartos_a_text_start_time_does_not_stop_later_samples(aartos):
    assert aartos("2026-01-01T00:00:00Z", (1, 54.7, 25.3, "hostile"))
    assert aartos(time.time() + 1, (2, 54.9, 25.9, "hostile"))


# ---- SAPIENT

def detection(**track):
    message = flex335.track_to_sapient(dict({"uid": "t1", "lat_deg": 54.7, "lon_deg": 25.3, "_ts": 1.0}, **track))
    return message.SerializeToString()


def test_sapient_air_vehicle_is_in_the_air_and_a_drone_stays_a_drone():
    for kind, entity in (("aircraft", "aircraft"), ("uav", "uav"), ("drone", "uav"), ("helicopter", "aircraft")):
        hints = flex335.hints_for_track(flex335.SapientDecoder().decode(detection(target_type=kind)).track)
        assert (hints["domain"], hints["entity"]) == ("air", entity), kind
    assert flex335.hints_for_track({"sapient_class": "Land Vehicle"})["domain"] == "land"


def test_sapient_own_round_trip_keeps_side_motion_and_the_delete():
    track = flex335.SapientDecoder().decode(detection(affiliation="hostile", speed_ms=20.0, heading_deg=90.0, vertical_rate_ms=2.0, _delete=True, coasting=True)).track
    assert flex335.hints_for_track(track)["affiliation"] == "hostile" and track["_delete"] is True
    assert abs(track["speed_ms"] - 20) < 0.01 and abs(track["heading_deg"] - 90) < 0.1 and track["vertical_rate_ms"] == 2.0


def test_sapient_nobody_on_a_socket_can_take_over_another_track():
    frame = detection(uid="ICAO-VICTIM", affiliation="friendly", _src="adsb")
    on_zenoh = flex335.new_decoder({"namespace": "x"}).decode(frame)[0]
    on_socket = flex335.new_decoder({"namespace": "x", "source_kind": "tcp_listen"}).decode(frame)[0]
    assert on_zenoh[0]["uid"] == "ICAO-VICTIM"
    assert on_socket[0]["uid"].startswith("sapient-") and on_socket[0]["_src"] == "SAPIENT FLEX 335" and on_socket[1]["affiliation"] == "unknown"


def test_sapient_node_ids_are_bounded():
    decoder = flex335.SapientDecoder()
    for n in range(flex335.MAX_NODES + 50):
        decoder.nodes[str(n)] = flex335.NodeState()
    decoder.decode(detection())
    assert len(decoder.nodes) <= flex335.MAX_NODES + 50


# ---- JSON family

def test_json_objects_of_two_feeds_are_two_objects():
    a, b = ingest({"id": 1, "lat": 54, "lon": 25}, "org-a")[0][0], ingest({"id": 1, "lat": 54, "lon": 25}, "org-b")[0][0]
    assert a["uid"] != b["uid"]
    assert ingest({"id": 0, "lat": 54, "lon": 25})[0][0]["callsign"] == "0"
    m = [mqtt_json.normalize({"id": 1, "lat": 54, "lon": 25}, topic)["uid"] for topic in ("a/x", "b/x")]
    assert m[0] != m[1]


def test_json_a_number_or_a_truck_is_no_aircraft():
    for payload in ({"id": 480123}, {"id": "100234", "affiliation": "friendly", "label": "truck"}, {"id": "4007f2", "affiliation": "friendly"}):
        (record, hints), = ingest(dict(payload, lat=54, lon=25))
        assert "icao24" not in record and hints["dimension"] == "land", payload
    assert ingest({"id": "4007F2", "lat": 54, "lon": 25})[0][0]["icao24"] == "4007f2"


def test_json_reads_what_it_writes_and_survives_a_text_device():
    track = {"uid": "t", "lat_deg": 54.0, "lon_deg": 25.0, "geo_alt_m": 120.0, "speed_ms": 9.0, "heading_deg": 45.0}
    (record, _), = ingest(generic_json.to_payload(track))
    assert (record["geo_alt_m"], record["speed_ms"], record["heading_deg"]) == (120.0, 9.0, 45.0)
    assert ingest({"id": "x", "lat": 54, "lon": 25, "device": "sensor-1", "metadata": 5})
    assert ingest({"id": "x", "lat": 54, "lon": 25, "cot_type": "a-h-G"})[0][1]["slot"] == "hostile"


def test_geojson_every_feature_of_a_collection():
    features = [{"type": "Feature", "id": n, "geometry": {"type": "Point", "coordinates": [25 + n, 54]}, "properties": {"speed_ms": 3}} for n in range(3)]
    out = [r for r, _ in geojson.decode(json.dumps({"type": "FeatureCollection", "features": features}).encode(), "o")]
    assert len({r["uid"] for r in out}) == 3 and out[0]["speed_ms"] == 3.0


def test_nobody_is_at_zero_zero():
    assert not finite.usable({"lat_deg": 0.0, "lon_deg": 0.0}) and finite.usable({"lat_deg": 0.0, "lon_deg": 25.0}) and finite.usable({"_delete": True})


def test_a_route_without_an_id_is_one_route():
    line = {"type": "LineString", "coordinates": [[25.0, 54.0], [25.1, 54.1]]}
    assert mission_route.normalize(dict(line), now=10.0)["uid"] == mission_route.normalize(dict(line), now=99.0)["uid"]
    assert mission_route.normalize({"type": "LineString", "coordinates": [[25.0, 54.0], [float("nan"), 54.1]]}) is None
    feature = {"type": "Feature", "id": "r", "geometry": line, "properties": {"valid_from": "2026-01-01T00:00:00Z"}}
    assert mission_route.normalize(feature)["valid_from"] == 1767225600.0


def test_sensor_health_says_how_the_sensor_is_not_where(tmp_path, monkeypatch):
    monkeypatch.setenv("POD_STATE_DIR", str(tmp_path))
    radar_privacy._cache.clear()
    (record, hints), = sensor_health.decode(json.dumps({"sensor_id": "radar-1", "lat": 54.1, "lon": 25.2, "alt": 3, "status": "ok"}).encode(), "site-a")
    record, hints = checks.make_transforms(["sensor_privacy"], "root", None)["sensor_privacy"](record, dict(hints))
    assert record["health_status"] == "ok" and "lat_deg" not in record and "lon_deg" not in record and hints["json_only"] is True
    radar_privacy._cache.clear()


# ---- CAP

def alert(identifier="A1", kind="Alert", status="Actual", area="<circle>54.5,25.1 5</circle>", references=""):
    return """<alert xmlns="urn:oasis:names:tc:emergency:cap:1.2"><identifier>{}</identifier><sender>s</sender><sent>2026-01-01T00:00:00+00:00</sent>
<status>{}</status><msgType>{}</msgType><scope>Public</scope>{}<info><event>e</event><urgency>Immediate</urgency><severity>Severe</severity><certainty>Observed</certainty>
<area><areaDesc>Road sectors 12 14 closed</areaDesc>{}</area></info></alert>""".format(
        identifier, status, kind, "<references>{}</references>".format(references) if references else "", area).encode()


def test_cap_only_a_real_alert_is_active():
    active = {name: cap.parse_cap(alert(**kw))[0]["cap_active"] for name, kw in
              (("alert", {}), ("update", {"kind": "Update"}), ("cancel", {"kind": "Cancel"}), ("test", {"status": "Test"}), ("exercise", {"status": "Exercise"}))}
    assert active == {"alert": True, "update": True, "cancel": False, "test": False, "exercise": False}


def test_cap_a_cancel_takes_the_alert_away():
    decoder = cap.new_decoder({})
    first = decoder.decode(alert())[0][0]
    out = [r for r, _ in decoder.decode(alert("A2", "Cancel", references="s,A1,2026-01-01T00:00:00+00:00"))]
    assert [(r["uid"], r["_delete"]) for r in out if r.get("_delete")] == [(first["uid"], True)]


def test_cap_geometry():
    polygon, = cap.parse_cap(alert(area="<polygon>54,25\n54,26\n55,26\n54,25</polygon>"))
    assert polygon["geometry"]["type"] == "Polygon"
    place, = cap.parse_cap(alert(area="<circle>54.5,25.1 0</circle>"))
    assert (place["lat_deg"], place["lon_deg"]) == (54.5, 25.1)
    assert cap.parse_cap(alert(area="")) == []                   # "Road sectors 12 14" is not a position


# ---- CoT, NFFI, NVG

def event(uid="u", point='lat="54" lon="25" hae="9999999" ce="9999999" le="9999999"'):
    return '<event version="2.0" uid="{}" type="a-f-G" time="2026-01-01T00:00:00Z" start="2026-01-01T00:00:00Z" stale="2026-01-01T00:01:00Z" how="m-g"><point {}/></event>'.format(uid, point).encode()


def test_cot_unknown_height_is_no_height():
    record = cot.decode(event())[0][0]
    assert not {"alt_m", "geo_alt_m", "ce_m", "le_m"} & set(record)
    assert cot.decode(event(point='lat="54" lon="25" hae="120" ce="5" le="5"'))[0][0]["geo_alt_m"] == 120.0


def test_cot_a_self_closing_event_does_not_swallow_the_next():
    buffer = bytearray(b'<event uid="ping"/>' + event("real"))
    assert cot.split_frames(buffer) == [event("real")]


def test_nffi_units_without_a_transponder_are_told_apart():
    def unit(name):
        return nffi._parse_track(nffi.ET.fromstring("<track><positionalData><trackSource><sourceSystem><system>S</system><subsystem>B</subsystem></sourceSystem>"
                                                    "</trackSource><coordinates><latitude>54</latitude><longitude>25</longitude></coordinates></positionalData>"
                                                    "<identificationData><unitShortName>{}</unitShortName></identificationData></track>".format(name)))["uid"]
    assert unit("alpha") != unit("bravo")


def test_nvg_groups_infinite_colours_and_open_symbol_places():
    document = ('<nvg xmlns="https://tide.act.nato.int/schemas/2012/10/nvg" version="2.0.0"><g><g><point uri="a" x="25" y="54" symbol="app6b:SFGPUCI----"/></g></g>'
                '<polyline uri="b" points="25,54 26,55" style="stroke:rgb(1e999%,0,0)"/></nvg>').encode()
    assert {r["uid"].rsplit(":", 1)[-1] for r, _ in nvg.decode(document)} == {"a", "b"}
    for sidc in ("S*GPUCI----", "S-GPUCI----"):
        assert nvg.hints_for({"sidc": sidc})["domain"] == "land"


# ---- STANAG

LINK = {"track_num": 2750, "affiliation": "hostile", "lat_deg": 54.687157, "lon_deg": 25.279652, "alt_baro_ft": 36000, "speed_ms": 231.5, "heading_deg": 271.0}


def link16(*messages):
    return [r for r, _ in stanag.new_decoder({"variant": "5516"}).decode(stanag._5516_encode_jreap(list(messages)), "x")]


def test_link16_tracks_have_a_name_of_their_own():
    a, b = link16(("J3.2", LINK), ("J3.2", dict(LINK, lat_deg=54.8)))
    own, = link16(("J2.2", dict(LINK, alt_baro_ft=1000)))
    assert a["uid"] == b["uid"] and own["uid"] != a["uid"]


def test_link16_no_altitude_and_simulated():
    track, = link16(("J3.2", {k: v for k, v in LINK.items() if k != "alt_baro_ft"}))
    assert "alt_baro_ft" not in track
    pdu = bytearray(stanag._5516_encode_jreap([("J3.2", LINK)]))
    pdu[4 + 20 // 8] |= 0x80 >> (20 % 8)                         # bits 20-21: exercise/simulation
    assert stanag.new_decoder({"variant": "5516"}).decode(bytes(pdu), "x")[0][0]["simulated"] is True


def test_link16_a_continuation_word_starts_no_message():
    pdu = bytearray(stanag._5516_encode_jreap([("J3.2", LINK)]))
    pdu[4] |= 0x80                                               # word type 10
    assert stanag.new_decoder({"variant": "5516"}).decode(bytes(pdu), "x") == []


def test_4607_marks_simulated_targets_and_gives_the_height():
    dwell = {"dwell_index": 1, "dwell_time_s": 1.0, "sensor_lat_deg": 54.0, "sensor_lon_deg": 25.0, "sensor_alt_m": 9000.0, "dwell_area_center_lat_deg": 54.0,
             "dwell_area_center_lon_deg": 25.0, "dwell_area_range_half_extent_km": 5.0, "dwell_area_angle_half_extent_deg": 10.0}
    target = {"target_report_index": 1, "lat_deg": 54.1, "lon_deg": 25.1, "height_m": 120, "target_classification_code": 130}
    decoder = stanag.new_decoder({"variant": "4607"})
    a, = decoder.decode(stanag._4607_encode_packet({"platform_id": "JSTARS", "job_id": 1}, dwell, [target]), "x")
    b, = decoder.decode(stanag._4607_encode_packet({"platform_id": "OTHER", "job_id": 1}, dwell, [dict(target, target_classification_code=2)]), "x")
    assert a[0]["simulated"] is True and a[0]["geo_alt_m"] == 120.0 and "simulated" not in b[0] and a[0]["uid"] != b[0]["uid"]


def test_4609_a_flipped_bit_is_refused_and_two_places_are_not_mixed():
    decoder = stanag.new_decoder({"variant": "4609"})
    good = stanag._4609_encode_st0601({"sensor_lat_deg": 54.0, "sensor_lon_deg": 25.0})
    assert decoder.decode(good, "x")
    bad = bytearray(good)
    bad[good.index(b"\x0d\x04") + 2] ^= 0x40
    assert decoder.decode(bytes(bad), "x") == []
    mixed = stanag._4609_encode_st0601({"sensor_lon_deg": 10.0, "frame_center_lat_deg": 54.0, "frame_center_lon_deg": 25.0})
    assert decoder.decode(mixed, "x")[0][0]["lon_deg"] == pytest.approx(25.0, abs=1e-4)


def test_a_direction_finder_is_not_taken_for_the_mlat_that_fusion_redraws():
    """"ASTERIX CAT-20" is also how "ASTERIX CAT-205" begins: its positions reached no map."""
    from layers.vendors.tak import tak_layer
    held = [n for n in (20, 48, 205, 21, 62) if tak_layer._is_unfused_sensor_track({"_src": "ASTERIX CAT-{} Ed.1.0".format(n)}, "air/r/x")]
    assert held == [20, 48]


@pytest.mark.parametrize("kind", [1, 5, 13], ids=["mission", "job definition", "platform location"])
def test_4607_a_cut_off_extra_segment_does_not_drop_the_targets(kind):
    dwell = {"dwell_index": 1, "dwell_time_s": 1.0, "sensor_lat_deg": 54.0, "sensor_lon_deg": 25.0, "sensor_alt_m": 9000.0, "dwell_area_center_lat_deg": 54.0,
             "dwell_area_center_lon_deg": 25.0, "dwell_area_range_half_extent_km": 5.0, "dwell_area_angle_half_extent_deg": 10.0}
    target = {"target_report_index": 1, "lat_deg": 54.1, "lon_deg": 25.1, "target_classification_code": 2}
    packet = bytearray(stanag._4607_encode_packet({"platform_id": "P", "job_id": 1}, dwell, [target]) + bytes([kind]) + (7).to_bytes(4, "big") + b"\0\0")
    packet[2:6] = len(packet).to_bytes(4, "big")
    assert len(stanag.new_decoder({"variant": "4607"}).decode(bytes(packet), "x")) == 1


@pytest.mark.parametrize("lat,shown", [("54.7", 2), ("no", 1), (None, 1), (float("nan"), 1), (54.7, 2)])
def test_aartos_a_position_sent_as_text_is_read_and_a_bad_one_costs_only_itself(monkeypatch, lat, shown):
    monkeypatch.setattr(aartos_json, "_identities", {})
    trackings = [{"trackID": n, "trackValid": True, "positionValid": True, "latitude": la, "longitude": lo} for n, la, lo in ((1, lat, "25.3"), (2, 54.2, 25.9))]
    out = aartos_json.decode(json.dumps({"startTime": 100.0, "data": {"trackings": trackings}}).encode(), "h1")
    assert len([r for r, _ in out if r.get("lat_deg")]) == shown


def test_a_suspect_unit_keeps_its_kind_on_the_way_out():
    from layers.vendors.tak import tak_layer
    kind = tak_layer._tak_type("a-h-G")
    assert [kind({"cot_type": t}) for t in ("a-s-G-U-C-I", "a-j-G-U-C", "a-h-G-U-C", "a-u-A")] == ["a-h-G-U-C-I", "a-h-G-U-C", "a-h-G-U-C", "a-h-G"]
    assert tak_layer._tak_type("a-f-G")({"cot_type": "a-a-G-U-C"}) == "a-f-G-U-C"
