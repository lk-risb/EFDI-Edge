"""Each hard rule of a merge alone, on both sides of its limit and in both orders. The rules overlap (a drone under an airliner differs in class, height, speed
and heading), so an end-to-end test stays green when one of them breaks. Here every other fact agrees, so only the rule under test can speak."""
from types import SimpleNamespace

import pytest

from translator.fusion import track_merge
from translator.fusion.track_merge import Settings

S = Settings()
# Two radars, one aircraft without a transponder: nothing speaks against one object.
SAME = {"dim": "air", "aff": "", "keyed": "", "peer": False, "rank": 0, "alt": 3000.0, "speed": 100.0, "speed_known": True, "heading": 90.0, "ident": {},
        "simulated": False, "lat": 54.0, "lon": 25.0, "t": 1000.0, "uav": False, "transponder": False}
NORTH = 1 / 111_195.0          # degrees of latitude for one metre


def contradiction(x: dict, y: dict, **base):
    first, second = dict(SAME, **{**base, **x}), dict(SAME, **{**base, **y})
    reasons = {track_merge._contradiction(S, first, second), track_merge._contradiction(S, second, first)}
    assert len(reasons) == 1, "the order of the two must not matter: {}".format(reasons)
    return reasons.pop()


def veto(x: dict, y: dict, sources=("radar 1/1", "radar 1/2"), **base):
    copies = [SimpleNamespace(source=source, attrs=dict(SAME, **{**base, **facts})) for source, facts in zip(sources, (x, y))]
    reasons = {track_merge._veto(S, *copies), track_merge._veto(S, *copies[::-1])}
    assert len(reasons) == 1, "the order of the two must not matter: {}".format(reasons)
    return reasons.pop()


def test_two_equal_copies_are_one_object():
    assert contradiction({}, {}) is None and veto({}, {}) is None


@pytest.mark.parametrize("x,y,reason", [
    ({"dim": "air"}, {"dim": "sea"}, "dimension"),
    ({"aff": "friendly"}, {"aff": "hostile"}, "affiliation"),
    ({"aff": "friendly"}, {"aff": "neutral"}, "affiliation"),
    ({"aff": "hostile"}, {"aff": "hostile"}, None),
    ({"aff": "hostile"}, {"aff": ""}, None),                                                  # not stated is no contradiction
    ({"keyed": "4ca7b5"}, {"keyed": "4ca7b6"}, "two-icao"),
    ({"keyed": "4ca7b5"}, {"keyed": "4ca7b5"}, None),
    ({"keyed": "4ca7b5"}, {"keyed": ""}, None),
    ({"simulated": True}, {"simulated": False}, "simulated"),
    ({"simulated": True}, {"simulated": True}, None),
    # a drone and an aircraft that answers with a transponder
    ({"uav": True}, {"transponder": True}, "class"),
    ({"uav": True, "transponder": True}, {"transponder": True}, "class"),
    ({"uav": True}, {"uav": True, "transponder": True}, None),                                # a drone with a transponder is still a drone
    ({"uav": True}, {}, None),                                                                # the other radar does not know the class
    ({}, {"transponder": True}, None),                                                        # said by _veto, not a contradiction
    # height: 300 m
    ({"alt": 3000.0}, {"alt": 3300.0}, None),
    ({"alt": 3000.0}, {"alt": 3300.1}, "altitude"),
    ({"alt": None}, {"alt": 9000.0}, None),
    # names
    ({"ident": {"callsign": "lo123"}}, {"ident": {"callsign": "lo124"}}, "identity"),
    ({"ident": {"callsign": "lo123"}}, {"ident": {"callsign": "lo123"}}, None),
    ({"ident": {"callsign": "lo123"}}, {"ident": {"squawk": "4271"}}, None),
    ({"ident": {"callsign": "lo123", "squawk": "4271"}}, {"ident": {"callsign": "lo123", "squawk": "4272"}}, "identity"),
    ({"ident": {"callsign": "lo123"}, "keyed": "4ca7b5"}, {"ident": {"callsign": "lot123"}, "keyed": "4ca7b5"}, None),      # the address outranks the names
    ({"ident": {"callsign": "lo123"}, "keyed": "4ca7b5"}, {"ident": {"callsign": "lot123"}, "keyed": ""}, "identity"),
    # speed: 30 % of the faster one, at least 5 m/s
    ({"speed": 100.0}, {"speed": 70.0}, None),
    ({"speed": 100.0}, {"speed": 69.9}, "speed"),
    ({"speed": 0.0}, {"speed": 5.0}, None),
    ({"speed": 0.0}, {"speed": 5.1}, "speed"),
    ({"speed": 0.0}, {"speed": 100.0}, "speed"),                                              # a hovering drone beside a passing aircraft
    ({"speed": 0.0, "speed_known": False}, {"speed": 100.0}, None),
    # heading: 45 degrees, when both move
    ({"heading": 90.0}, {"heading": 135.0}, None),
    ({"heading": 90.0}, {"heading": 135.1}, "heading"),
    ({"heading": 350.0}, {"heading": 30.0}, None),                                            # over north
    ({"heading": 350.0}, {"heading": 36.0}, "heading"),
    ({"heading": None}, {"heading": 270.0}, None),
])
def test_one_fact_that_differs(x, y, reason):
    assert contradiction(x, y) == reason


@pytest.mark.parametrize("speeds,reason", [((2.0, 3.0), None), ((3.0, 2.0), None), ((2.1, 2.1), "heading"), ((0.0, 0.0), None)])
def test_a_heading_counts_only_when_both_move(speeds, reason):
    assert contradiction({"heading": 0.0, "speed": speeds[0]}, {"heading": 180.0, "speed": speeds[1]}) == reason


@pytest.mark.parametrize("dimension,limit", [("air", S.air_m), ("land", S.surface_m), ("sea", S.surface_m)])
def test_the_distance_cap(dimension, limit):
    still = {"dim": dimension, "speed": 0.0, "alt": None}
    assert contradiction({}, {"lat": 54.0 + (limit - 2) * NORTH}, **still) is None
    assert contradiction({}, {"lat": 54.0 + (limit + 2) * NORTH}, **still) == "distance"


def test_height_is_no_rule_for_ships_and_vehicles():
    for dimension in ("land", "sea"):
        assert contradiction({"alt": 0.0}, {"alt": 900.0}, dim=dimension) is None


def test_the_older_copy_is_moved_on_before_the_distance_is_measured():
    """100 m/s east for 10 s: the two reports are 1000 m apart and one aircraft."""
    ahead = {"lon": 25.0 + 1000 * NORTH / 0.587785, "t": 1010.0}
    assert contradiction({}, ahead) is None and track_merge._apart_m(dict(SAME), dict(SAME, **ahead)) < 5
    assert track_merge._apart_m(dict(SAME), dict(SAME, lat=54.0 + 1000 * NORTH)) == pytest.approx(1000, abs=2)


@pytest.mark.parametrize("x,y,reason", [
    ({"keyed": "4ca7b5", "transponder": True}, {"keyed": "4ca7b5", "transponder": True}, "two-icao"),          # one address is one marker already
    # one with a transponder, one without: the dark one must not vanish behind the other
    ({"transponder": True}, {}, "transponder"),
    ({"transponder": True, "keyed": "4ca7b5"}, {"transponder": True}, "transponder"),
    ({"transponder": True, "keyed": "4ca7b5", "ident": {"squawk": "4271"}}, {"transponder": True, "ident": {"squawk": "4271"}}, None),
    ({"transponder": True, "keyed": "4ca7b5", "ident": {"squawk": "4271"}}, {"transponder": True, "ident": {"squawk": "4272"}}, "transponder"),
    ({"transponder": True, "keyed": "4ca7b5", "ident": {"squawk": "4271"}}, {"transponder": True}, "transponder"),
    ({"transponder": True, "keyed": "4ca7b5", "ident": {"callsign": "lo123"}}, {"transponder": True, "ident": {"callsign": "lo123"}}, "transponder"),
    ({"transponder": True}, {"transponder": True}, None),
    ({"alt": 3000.0}, {"alt": 4000.0}, "altitude"),                                            # a contradiction holds here too
])
def test_what_two_radars_may_not_join(x, y, reason):
    assert veto(x, y) == reason


def test_one_radar_does_not_report_one_target_twice():
    assert veto({}, {}, sources=("radar 1/1", "radar 1/1")) == "same-source"


@pytest.mark.parametrize("x,y,reason", [
    ({}, {}, None),                                                                            # speed, heading and place agree
    ({"speed": 100.0}, {"speed": 85.0}, None),
    ({"speed": 100.0}, {"speed": 84.9}, "no-agreement"),
    ({"speed": 6.0}, {"speed": 1.0}, None),                                                    # at least 5 m/s
    ({"heading": 90.0}, {"heading": 110.0}, None),
    ({"heading": 90.0}, {"heading": 110.1}, "no-agreement"),
    ({"lat": 54.0}, {"lat": 54.0 + 498 * NORTH}, None),
    ({"lat": 54.0}, {"lat": 54.0 + 502 * NORTH}, "no-agreement"),
    ({"speed_known": False}, {}, "no-agreement"),                                              # equal by accident: nobody measured it
    ({"aff": "friendly"}, {"aff": "hostile"}, "affiliation"),                                  # a contradiction is never outvoted by equal motion
    ({"uav": True}, {"uav": False, "transponder": True, "ident": {"squawk": "4271"}}, "transponder"),
    ({"heading": None}, {}, "no-agreement"),
    ({"alt": 3000.0}, {}, "no-agreement-or-none"),
])
def test_without_a_height_on_both_everything_else_must_agree_tightly(x, y, reason):
    got = veto(x, y, alt=None)
    if reason == "no-agreement-or-none":                                                       # a height on one side only changes nothing: motion decides
        assert got is None and veto(dict(x, heading=90.0), {"heading": 120.0}, alt=None) == "no-agreement"
    else:
        assert got == reason


def test_an_equal_name_or_the_surface_needs_no_tight_agreement():
    far = {"lat": 54.0 + 900 * NORTH}
    assert veto({"ident": {"squawk": "4271"}}, dict(far, ident={"squawk": "4271"}), alt=None) is None
    assert veto({}, far, alt=None) == "no-agreement"
    assert veto({"heading": None}, {"heading": None}, alt=None, dim="land") is None


def test_two_equal_heights_need_no_motion():
    assert veto({"speed_known": False, "speed": 0.0, "heading": None}, {}) is None


@pytest.mark.parametrize("stamp,used", [(995.0, 995.0), (940.0, 940.0), (939.9, 1000.0), (1005.0, 1005.0), (1005.1, 1000.0), (None, 1000.0), (True, 1000.0), ("995", 1000.0)])
def test_the_time_of_a_report(stamp, used):
    assert track_merge._report_time({"_ts": stamp}, 1000.0) == used
