"""correlate.py: the cross-source correlator (filter, error-based gate, sensor and clock offsets, least-cost assignment, trace)."""

import math
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "compose"))

from translator.fusion.correlate import Correlator, Params, _hungarian, _to_deg  # noqa: E402

LAT0, LON0 = 54.7, 25.3


def deg(east, north):
    return _to_deg(east, north, LAT0, LON0)


def plain(**kw):
    """No sensor or clock offset learned, traces kept: the unit tests read exact geometry."""
    base = dict(bias_sigma_m={"air": 0.0, "surface": 0.0}, time_sigma_s=0.0, trace_max=5000)
    base.update(kw)
    return Correlator(Params(**base))


def report(c, key, source, t, east, north, ce=20.0, course=None, speed=None):
    lat, lon = deg(east, north)
    return c.ingest(key, source, "air", t, lat, lon, ce=ce, course=course, speed=speed)


def test_hungarian_finds_the_least_total_not_the_greedy_one():
    cost = [[1.0, 2.0], [1.1, 10.0]]            # greedy row 0 takes column 0 (1.0) and leaves row 1 with 10.0
    assert _hungarian(cost) == [1, 0]           # 2.0 + 1.1 = 3.1


def test_one_close_track_cannot_take_another_ones_match():
    c = plain()
    report(c, "a/X", "a", 0.0, 0.0, 0.0)
    report(c, "a/Y", "a", 0.0, 100.0, 0.0)
    c.tick(0.0)
    report(c, "b/1", "b", 0.5, 60.0, 0.0)        # nearer to Y
    report(c, "b/2", "b", 0.5, 140.0, 0.0)       # fits only Y
    c.tick(0.5)
    assert c.system_of["b/1"] == c.system_of["a/X"] and c.system_of["b/2"] == c.system_of["a/Y"]
    choices = [r for r in c.trace if r["stage"] == "assign" and r["test"] == "choice"]
    assert {r["a"]: r["b"] for r in choices[-2:]} == {"b/1": c.system_of["a/X"], "b/2": c.system_of["a/Y"]}


def test_the_gate_follows_the_reported_error():
    for ce, joined in ((5.0, False), (60.0, True)):             # 120 m apart: far for 5 m errors, close for 60 m errors
        c = plain()
        report(c, "a/1", "a", 0.0, 0.0, 0.0, ce=ce)
        c.tick(0.0)
        report(c, "b/1", "b", 0.0, 120.0, 0.0, ce=ce)
        c.tick(0.0)
        assert (c.system_of["a/1"] == c.system_of["b/1"]) is joined, ce


def test_one_source_never_twice_in_a_system_track_and_a_veto_is_final():
    c = plain()
    report(c, "a/1", "a", 0.0, 0.0, 0.0)
    report(c, "a/2", "a", 0.0, 5.0, 0.0)
    c.tick(0.0)
    assert c.system_of["a/1"] != c.system_of["a/2"]
    c = Correlator(Params(bias_sigma_m={"air": 0.0, "surface": 0.0}, trace_max=100), veto=lambda a, b: "affiliation")
    report(c, "a/1", "a", 0.0, 0.0, 0.0)
    c.tick(0.0)
    report(c, "b/1", "b", 0.0, 1.0, 0.0)
    c.tick(0.0)
    assert c.system_of["a/1"] != c.system_of["b/1"]
    assert any(r["test"] == "veto" and r["value"] == "affiliation" and r["pass"] is False for r in c.trace)


def test_every_test_is_a_trace_record():
    c = plain()
    report(c, "a/1", "a", 0.0, 0.0, 0.0)
    c.tick(0.0)
    report(c, "b/1", "b", 0.0, 10.0, 0.0)
    c.tick(0.0)
    gate = next(r for r in c.trace if r["stage"] == "gate")
    assert set(gate) >= {"stage", "a", "b", "test", "value", "limit", "pass"}
    assert gate["test"] == "mahalanobis" and gate["limit"] == 18.42 and gate["pass"] is True and gate["value"] < 1
    snap = c.snapshot()
    assert snap["systems"] == {c.system_of["a/1"]: ["a/1", "b/1"]}


def test_a_turning_target_switches_to_the_maneuver_model():
    c = plain()
    east = north = 0.0
    heading, speed = 90.0, 200.0
    mu_straight = None
    for step in range(60):
        t = float(step)
        if step >= 30:
            heading += 6.0                      # a hard turn
        east += speed * math.sin(math.radians(heading))
        north += speed * math.cos(math.radians(heading))
        report(c, "a/1", "a", t, east, north, ce=10.0)
        if step == 29:
            mu_straight = c.entities["a/1"].mu[1]
    assert mu_straight < 0.2 < c.entities["a/1"].mu[1]


def test_a_report_far_off_its_prediction_restarts_the_filter_and_leaves_the_group():
    c = plain()
    report(c, "a/1", "a", 0.0, 0.0, 0.0)
    c.tick(0.0)
    report(c, "b/1", "b", 0.0, 5.0, 0.0)
    c.tick(0.0)
    assert c.system_of["a/1"] == c.system_of["b/1"]
    report(c, "b/1", "b", 1.0, 20000.0, 0.0)          # the sensor's number now names another object 20 km away
    assert "b/1" in c.restarted
    c.tick(1.0)
    assert c.system_of["a/1"] != c.system_of["b/1"]


def test_a_sensor_offset_is_learned_and_taken_out():
    c = Correlator(Params(time_sigma_s=0.0))
    for step in range(40):
        t = float(step)
        report(c, "a/1", "a", t, 100.0 * t, 0.0, ce=15.0, course=90.0, speed=100.0)
        report(c, "b/1", "b", t, 100.0 * t + 250.0, 0.0, ce=15.0, course=90.0, speed=100.0)     # sensor b sits 250 m east
        c.tick(t)
    assert c.system_of["a/1"] == c.system_of["b/1"]
    state = c.snapshot()["bias"]["air:a|b"]
    assert abs(state["east"] - 250.0) < 30.0 and abs(state["north"]) < 30.0 and state["pairs"] > 20


def test_a_clock_offset_is_told_from_a_position_offset():
    """Sensor b stamps its reports 1 s late. Two targets flying opposite ways see opposite along-track offsets: a clock error, not a bias."""
    c = Correlator(Params())
    for step in range(80):
        t = float(step)
        for name, sign, north in (("1", 1.0, 0.0), ("2", -1.0, 5000.0)):
            east = sign * 200.0 * t
            report(c, "a/" + name, "a", t, east, north, ce=15.0, course=90.0 if sign > 0 else 270.0, speed=200.0)
            report(c, "b/" + name, "b", t + 1.0, east, north, ce=15.0, course=90.0 if sign > 0 else 270.0, speed=200.0)
        c.tick(t + 1.0)
    state = c.snapshot()["bias"]["air:a|b"]
    assert abs(state["time_offset_ms"] - 1000.0) < 200.0, state       # b's clock runs 1 s ahead of a's
    assert abs(state["east"]) < 60.0, state


def test_combined_estimate_weights_by_error():
    c = plain()
    report(c, "a/1", "a", 0.0, 0.0, 0.0, ce=5.0)
    c.tick(0.0)
    report(c, "b/1", "b", 0.0, 40.0, 0.0, ce=50.0)
    c.tick(0.0)
    est = c.estimate(c.system_of["a/1"], 0.0)
    lat, lon = deg(0.0, 0.0)
    east = (est["lon"] - lon) * math.cos(math.radians(lat)) * 6371008.8 * math.pi / 180
    assert 0.0 < east < 2.0                                         # the 5 m report weighs 100 times the 50 m one


def test_a_track_not_heard_for_the_stale_time_is_dropped():
    c = plain(stale_s=30.0)
    report(c, "a/1", "a", 0.0, 0.0, 0.0)
    c.tick(0.0)
    c.tick(31.0)
    assert "a/1" not in c.entities and not c.systems
