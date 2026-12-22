"""What happens around a merge: who is drawn, when a copy comes back, and which reports never take part. Two radars see one aircraft; the tests change one
thing about it."""
import math

import pytest

from translator.fusion.track_merge import About, CrossSourceIndex, Settings, TrackMerge, TransponderNames

T0 = 1000.0
STEP = 0.00357                 # degrees of longitude in one second at 230 m/s
AIR = About(source="a", dimension="air")


def radar(sic, **more):
    return {"_kind": "radar", "sac": 1, "sic": sic, "uid": f"1-{sic}-7", "lat_deg": 54.7, "lon_deg": 25.3, "alt_m": 10000.0, "speed_ms": 230.0,
            "heading_deg": 90.0, **more}


def adsb(**more):
    return {"_kind": "adsb", "icao24": "4ca7b1", "callsign": "RYR123", "squawk": "4512", "lat_deg": 54.7, "lon_deg": 25.3, "alt_m": 10000.0,
            "speed_ms": 230.0, "heading_deg": 90.0, **more}


def fly(index, tracks, start=0, seconds=12, about=AIR):
    """Every track reports once a second along the same line. The ids hidden at the end."""
    for second in range(start, start + seconds):
        for track in tracks:
            index.observe({**track, "lon_deg": track["lon_deg"] + second * STEP}, T0 + second, about)
    return dict(index.snapshot()["pairs"])


def merged(index=None):
    index = index or CrossSourceIndex()
    assert fly(index, [radar(1), radar(2)]) == {"1-2-7": "1-1-7"}
    index.drain_released()
    return index


# Which reports take part

@pytest.mark.parametrize("change", [
    {"sac": None}, {"sic": None}, {"peer": "peer-x"}, {"_kind": "adsb"},
    {"geometry": {"type": "Point"}}, {"is_online": True}, {"sensor_id": "s1"},
    {"confirmed": False}, {"coasting": True}, {"coasted": True},
    {"lat_deg": math.nan}, {"lat_deg": 91.0}, {"lon_deg": math.inf}, {"speed_ms": math.nan}, {"heading_deg": math.nan}, {"lat_deg": "north"},
    {"uid": "1-2-7-TRAIL"},
])
def test_a_report_that_is_no_measurement_of_a_moving_object_joins_nothing(change):
    index = CrossSourceIndex()
    assert fly(index, [radar(1), {**radar(2), **change}]) == {}
    assert len(index.snapshot()["correlator"]["systems"]) <= 1


@pytest.mark.parametrize("about", [About(source="a", dimension=""), About(source="a", dimension="space"), About(source="a", dimension="air", fixed=True)])
def test_a_status_a_zone_or_a_satellite_joins_nothing(about):
    assert fly(CrossSourceIndex(), [radar(1), radar(2)], about=about) == {}


def test_a_detection_of_a_sensor_does_take_part():
    assert fly(CrossSourceIndex(), [radar(1), radar(2, sensor_id="s1", object_id="o1")]) == {"1-2-7": "1-1-7"}


def test_a_radar_track_with_a_call_sign_answers_a_transponder_and_a_dark_one_beside_it_does_not():
    assert fly(CrossSourceIndex(), [radar(1, callsign="LOT5AB"), radar(2)]) == {}


# When a pair is made

def test_a_pair_needs_the_time_and_the_reports():
    quick = CrossSourceIndex(Settings(confirm_s=0.0, confirm_n=6))
    assert fly(quick, [radar(1), radar(2)], seconds=5) == {} and fly(quick, [radar(1), radar(2)], start=5, seconds=3) != {}
    slow = CrossSourceIndex(Settings(confirm_s=8.0, confirm_n=1))
    assert fly(slow, [radar(1), radar(2)], seconds=8) == {} and fly(slow, [radar(1), radar(2)], start=8, seconds=3) != {}


def test_the_hold_starts_again_when_the_pair_was_not_heard():
    index = CrossSourceIndex(Settings(confirm_s=5.0, max_age_s=30.0))
    assert fly(index, [radar(1), radar(2)], seconds=4) == {}
    assert fly(index, [radar(1), radar(2)], start=60, seconds=3) == {}             # a minute later: not "held for a minute"


# Which copy is drawn

def test_the_copy_with_the_address_is_drawn_whatever_its_id():
    pairs = fly(CrossSourceIndex(), [radar(1, squawk="4512"), radar(2, icao24="4ca7b1", squawk="4512")])
    assert pairs == {"1-1-7": "1-2-7"}


def test_a_better_copy_that_joins_later_does_not_replace_the_one_that_is_drawn():
    index = CrossSourceIndex()
    first, second, third = radar(2), radar(3), radar(1)                            # "1-1-7" would win a fresh choice
    assert fly(index, [first, second]) == {"1-3-7": "1-2-7"}
    assert fly(index, [first, second, third], start=12) == {"1-3-7": "1-2-7", "1-1-7": "1-2-7"}


def test_a_copy_that_gets_an_address_comes_back_and_the_others_follow_it():
    index = CrossSourceIndex()
    assert fly(index, [radar(1, squawk="4512"), radar(2, squawk="4512")]) == {"1-2-7": "1-1-7"}
    index.drain_released()
    pairs = fly(index, [radar(1, squawk="4512"), radar(2, squawk="4512", icao24="4ca7b1")], start=12)
    assert "1-2-7" not in pairs and "1-2-7" in dict(index.drain_released())


# When a copy comes back

def test_a_hidden_copy_comes_back_once_when_the_drawn_one_is_deleted():
    index = merged()
    index.observe({"uid": "1-1-7", "_delete": True}, T0 + 12, AIR)
    assert index.drain_released() == [("1-2-7", {"keeper": "1-1-7", "source": "radar 1/2"})]
    assert index.drain_released() == [] and index.describe("1-2-7") == {} and index.kept_for("1-2-7") == "1-2-7"


def test_a_hidden_copy_comes_back_when_the_drawn_one_falls_silent():
    index = merged()
    assert fly(index, [radar(2)], start=12, seconds=45) == {}
    assert [uid for uid, _ in index.drain_released()] == ["1-2-7"]


def test_a_hidden_copy_comes_back_when_it_flies_away():
    index = merged()
    for second in range(12, 40):
        away = (second - 12) * 0.004                                               # about 450 m every second
        index.observe(radar(1, lon_deg=25.3 + second * STEP), T0 + second, AIR)
        index.observe(radar(2, lon_deg=25.3 + second * STEP, lat_deg=54.7 + away, heading_deg=0.0), T0 + second, AIR)
    assert index.snapshot()["pairs"] == {} and [uid for uid, _ in index.drain_released()] == ["1-2-7"]


def test_a_second_target_beside_the_pair_ends_it():
    """Radar 2 now sees two objects there: nobody can say which of them radar 1 sees."""
    index = merged()
    twin = radar(2, uid="1-2-8", lat_deg=54.7003)
    assert fly(index, [radar(1), radar(2), twin], start=12) == {}
    assert "1-2-7" in dict(index.drain_released())
    assert any(d["stage"] == "release" and d["test"] == "ambiguous" and d["pass"] is False for d in index.decisions)


# The combined position

def test_the_drawn_marker_moves_to_the_combined_position_but_never_far():
    pair = [radar(1), radar(2, lat_deg=54.7009)]                                   # 100 m apart
    index = CrossSourceIndex()
    assert fly(index, pair) == {"1-2-7": "1-1-7"}
    moved = index.fused("1-2-7")
    assert 0 < moved["fused_dlat"] < 0.0009 and moved["fused_ce_m"] > 0
    assert index.fused("1-1-7") == {} and index.fused("unknown") == {}
    capped = CrossSourceIndex(Settings(fused_max_m=1.0))
    assert fly(capped, pair) == {"1-2-7": "1-1-7"} and capped.fused("1-2-7") == {}


# Names from ADS-B

def name(track, *others, at=1.0, about=AIR):
    names = TransponderNames(Settings())
    for other in others:
        names.saw(other, T0)
    return names.name(track, T0 + at, about)[0]


def test_a_drone_never_takes_the_name_of_an_aircraft_with_its_squawk():
    assert name(radar(1, squawk="4512"), adsb())["callsign"] == "RYR123"
    assert "callsign" not in name(radar(1, squawk="4512", target_type="drone"), adsb())
    assert "callsign" not in name(radar(1, squawk="4512"), adsb(), about=About(source="a", dimension="air", uav=True))


@pytest.mark.parametrize("change", [{"alt_m": None}, {"lat_deg": None}, {"lon_deg": None}, {"squawk": "7000"}, {"squawk": None}])
def test_a_radar_track_without_a_height_a_place_or_an_own_squawk_takes_no_name(change):
    assert "callsign" not in name({**radar(1, squawk="4512"), **change}, adsb())


@pytest.mark.parametrize("change", [{"alt_m": None}, {"lat_deg": None}, {"lon_deg": None}])
def test_an_aircraft_that_does_not_say_where_it_is_gives_no_name_by_squawk(change):
    assert "callsign" not in name(radar(1, squawk="4512"), {**adsb(), **change})


def test_the_names_of_an_aircraft_end_with_its_last_report():
    age = Settings().adsb_age_s
    for track in (radar(1, icao24="4ca7b1"), radar(1, squawk="4512", lon_deg=25.3 + (age - 1) * STEP)):
        assert name(track, adsb(), at=age - 1)["callsign"] == "RYR123"
    for track in (radar(1, icao24="4ca7b1"), radar(1, squawk="4512", lon_deg=25.3 + age * STEP)):
        assert "callsign" not in name(track, adsb(), at=age)


def test_an_aircraft_that_changed_its_squawk_is_no_longer_found_by_the_old_one():
    assert "callsign" not in name(radar(1, squawk="4512"), adsb(), adsb(squawk="4513"))
    assert name(radar(1, squawk="4513"), adsb(), adsb(squawk="4513"))["callsign"] == "RYR123"


def test_an_aircraft_too_far_away_gives_no_name():
    assert name(radar(1, squawk="4512", lat_deg=54.73), adsb())["callsign"] == "RYR123"                 # 3.3 km
    assert "callsign" not in name(radar(1, squawk="4512", lat_deg=54.74), adsb())                       # 4.4 km


def test_the_radar_gives_the_place_and_ads_b_the_names():
    ours = name(radar(1, squawk="4512", lat_deg=54.71), adsb(vertical_rate_ms=3.0))
    assert (ours["lat_deg"], ours["callsign"], ours["vertical_rate_ms"], ours["_kind"], ours["sic"]) == (54.71, "RYR123", 3.0, "radar", 1)


def test_nothing_is_merged_when_the_setting_is_off():
    merge = TrackMerge(Settings(enabled=False))
    assert fly(merge.cross, [radar(1), radar(2)]) == {}


# A device says which tracks are one object

def fused_node(*members, **more):
    return {"uid": "node-1", "sapient_message_type": "detection_report", "sensor_id": "node", "object_id": "n1", "lat_deg": 54.7, "lon_deg": 25.3,
            "alt_m": 10000.0, "sapient_associated_detections": [{"node_id": s, "object_id": o} for s, o in members], **more}


def detection(number, **more):
    return {"uid": f"det-{number}", "sapient_message_type": "detection_report", "sensor_id": "s1", "object_id": f"o{number}", "lat_deg": 54.7,
            "lon_deg": 25.3, "alt_m": 10000.0, **more}


def test_a_detection_that_a_fusion_node_names_is_hidden_until_the_node_stops_naming_it():
    index = CrossSourceIndex()
    index.observe(detection(1), T0, AIR)
    assert index.observe(fused_node(("s1", "o1")), T0 + 1, AIR) == ["det-1"]
    assert index.describe("det-1")["keeper"] == "node-1" and index.drain_released() == []
    index.observe(fused_node(), T0 + 2, AIR)
    assert [uid for uid, _ in index.drain_released()] == ["det-1"]


def test_a_detection_comes_back_when_the_track_of_the_node_is_deleted_or_silent():
    index = CrossSourceIndex()
    index.observe(detection(1), T0, AIR)
    index.observe(fused_node(("s1", "o1")), T0 + 1, AIR)
    index.observe({"uid": "node-1", "_delete": True}, T0 + 2, AIR)
    assert [uid for uid, _ in index.drain_released()] == ["det-1"]
    index.observe(fused_node(("s1", "o1")), T0 + 3, AIR)
    late = T0 + 4 + Settings().max_age_s
    assert index.observe(detection(1), late, AIR) == [] and [uid for uid, _ in index.drain_released()] == ["det-1"]


def test_an_aircraft_of_ours_with_an_address_is_never_hidden_whatever_a_node_says():
    index = CrossSourceIndex()
    index.observe(detection(1, icao24="4ca7b1"), T0, AIR)
    assert index.observe(fused_node(("s1", "o1")), T0 + 1, AIR) == ["node-1"]           # the track of the node goes, not the aircraft
    index.observe({"uid": "node-1", "_delete": True}, T0 + 2, AIR)
    assert index.observe(fused_node(("s1", "o1"), icao24="4ca7b1"), T0 + 3, AIR) == []


def test_a_node_that_states_another_relation_hides_nothing():
    index, node = CrossSourceIndex(), fused_node(("s1", "o1"))
    node["sapient_associated_detections"][0]["association_type"] = "sibling"
    index.observe(detection(1), T0, AIR)
    assert index.observe(node, T0 + 1, AIR) == []


def test_only_the_named_detection_of_a_sensor_is_hidden():
    index = CrossSourceIndex()
    index.observe(detection(1), T0, AIR)
    index.observe(detection(2), T0, AIR)
    index.observe({**detection(3), "sapient_message_type": "status_report", "object_id": "o1"}, T0, AIR)
    assert index.observe(fused_node(("s1", "o1")), T0 + 1, AIR) == ["det-1"]


# What stands beside the pair

@pytest.mark.parametrize("change,one_object", [({}, True), ({"squawk": "0000"}, True), ({"squawk": "4512"}, False), ({"icao24": "4ca7b1"}, False)])
def test_a_dark_track_joins_only_a_track_without_a_transponder(change, one_object):
    assert bool(fly(CrossSourceIndex(), [radar(1, **change), radar(2)])) is one_object


def test_a_target_that_cannot_be_the_same_object_does_not_keep_a_pair_apart():
    above = radar(2, uid="1-2-8", alt_m=3000.0)                                     # seen by radar 2 at the same place, 7 km lower
    assert fly(CrossSourceIndex(), [radar(1), radar(2), above]) == {"1-2-7": "1-1-7"}


def test_a_merge_is_written_to_the_log_once_with_its_sources():
    index = merged()
    said = [d for d in index.decisions if d["stage"] == "merge"]
    assert [(d["a"], d["b"], d["pass"], d["sources"]) for d in said] == [("1-2-7", "1-1-7", True, ["radar 1/1", "radar 1/2"])]


# Nothing is kept for ever

def test_silent_tracks_are_forgotten():
    names, index = TransponderNames(Settings()), CrossSourceIndex()
    for number in range(50):
        names.saw(adsb(icao24=f"4ca{number:03x}", squawk=f"4{number // 8 % 8}{number % 8}2"), T0)
        index.observe(detection(number), T0, AIR)
    names.saw(adsb(), T0 + 1000)
    index.observe(detection(99), T0 + 1000, AIR)
    assert list(names._tracks) == ["4ca7b1"] and list(names._by_squawk) == ["4512"]
    assert list(index._links._rows) == ["det-99"] and len(index._links._by) == 1
