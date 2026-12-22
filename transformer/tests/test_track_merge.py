"""track_merge.py on its own and through direct mode: no Zenoh, and no way for data to say what measured it."""

import importlib
import json
import pathlib
import subprocess
import sys

import pytest

from translator.fusion.track_merge import KINDS, MEASURED, About, Settings, TrackMerge
from translator import engine

AIR = dict(dimension="air")
ROUTES = engine.load_routes()


def radar(sic, alt=10000.0, **more):
    return {"_kind": "radar", "sac": 1, "sic": sic, "uid": f"1-{sic}-7", "lat_deg": 54.7, "lon_deg": 25.3, "alt_m": alt, "speed_ms": 230.0, "heading_deg": 90.0, **more}


def adsb(**more):
    return {"_kind": "adsb", "icao24": "4ca7b1", "callsign": "RYR123", "squawk": "4512", "lat_deg": 54.7, "lon_deg": 25.3, "alt_m": 10000.0,
            "speed_ms": 230.0, "heading_deg": 90.0, **more}


def held(merge, *tracks, seconds=12):
    """The ids held back after all tracks have reported once a second."""
    out = set()
    for second in range(seconds):
        for source, track in tracks:
            report = merge.report(dict(track, lon_deg=25.3 + second * 0.00357), About(source=source, **AIR), 1000.0 + second)
            out = (out | set(report.hold)) - {uid for uid, _ in report.release}
    return out


def test_two_radars_on_one_target_are_one_track_and_the_detail_says_which():
    merge = TrackMerge()
    assert held(merge, ("a", radar(1)), ("a", radar(2))) == {"1-2-7"}
    assert merge.detail("1-2-7")["keeper"] == "1-1-7"


@pytest.mark.parametrize("kind", [None, "adsb", "detection", "telemetry", "made-up"])
def test_a_track_that_no_radar_measured_is_never_joined_by_position(kind):
    other = radar(2)
    other.pop("_kind")
    if kind:
        other["_kind"] = kind
    assert held(TrackMerge(), ("a", radar(1)), ("b", other)) == set()


def test_a_radar_track_takes_names_by_identity_and_an_unstated_one_takes_none():
    merge = TrackMerge()
    merge.report(adsb(), About(source="b", **AIR), 1000.0)
    named = merge.report(radar(1, squawk="4512"), About(source="a", **AIR), 1001.0).track
    assert named["callsign"] == "RYR123" and named["sic"] == 1
    assert "callsign" not in merge.report(radar(2), About(source="a", **AIR), 1001.0).track                      # beside it, no squawk: nameless
    unstated = {k: v for k, v in radar(3, squawk="4512").items() if k != "_kind"}
    assert "callsign" not in merge.report(unstated, About(source="a", **AIR), 1001.0).track
    assert "callsign" not in merge.report(radar(4, alt=300.0, squawk="4512"), About(source="a", **AIR), 1001.0).track     # a drone far below


def test_settings_come_from_the_environment_only_when_asked():
    asked = Settings.from_env({"FUSION_MERGE_AIR_M": "900", "FUSION_MERGE_CONFIRM_N": "4", "FUSION_CROSS_SOURCE": "0", "FUSION_CE_SOURCES": "a=30,b=x"})
    assert (asked.air_m, asked.confirm_n, asked.enabled, asked.ce_sources) == (900.0, 4, False, {"a": 30.0})
    assert Settings.from_env({}) == Settings()


def test_only_the_routes_state_a_kind_and_only_sensor_formats_do():
    stated = {}
    for name, route in ROUTES.items():
        for spec in [route, *(route.get("outputs") or {}).values()]:
            if spec.get("kind"):
                stated.setdefault(route["protocol"].rsplit(".", 1)[-1], set()).add(spec["kind"])
    assert stated == {"cat": MEASURED | {"adsb"}, "flex335": {"detection"}, "stanag": {"telemetry"}}
    assert set().union(*stated.values()) == KINDS


@pytest.mark.parametrize("name", ["generic_json", "mqtt", "geojson"])
def test_data_cannot_say_that_a_radar_measured_it(name):
    claim = {"uid": "X1", "id": "X1", "lat": 54.7, "lon": 25.3, "lat_deg": 54.7, "lon_deg": 25.3, "_kind": "radar", "sac": 1, "sic": 2}
    if name == "geojson":
        claim = {"type": "Feature", "id": "X1", "geometry": {"type": "Point", "coordinates": [25.3, 54.7]}, "properties": claim}
    route = dict(ROUTES[name], stages=[], transforms=[])
    out = engine.process(route, "root/raw/ingest/sensor/x", json.dumps(claim).encode(), "root", {})
    assert out and all("_kind" not in record for _, record in out)


def test_the_engine_writes_the_kind_of_the_route_over_the_datas(monkeypatch):
    class Protocol:
        @staticmethod
        def decode(_data, _origin):
            yield {"uid": "a", "_kind": "adsb"}, {"event": "track"}
    route = {"protocol": "x", "outputs": {"track": {"key": "{root}/air/x/radar/unknown/aircraft", "publish": "dual", "kind": "radar"}}}
    assert engine.process(route, "root/raw/x", b"", "root", {}, protocol=Protocol)[0][1]["_kind"] == "radar"


def test_direct_mode_draws_one_marker_and_loads_no_zenoh():
    script = """
import sys
from translator.c2 import Fanout, Merged
class Sink:
    name, seen = "sink", []
    def offer(self, topic, track): self.seen.append(track)
sink, merge = Sink(), Merged()
clock = [1000.0]
import translator.c2 as c2
c2.time = type("T", (), {"time": staticmethod(lambda: clock[0])})
out = Fanout([sink], "direct", merge=merge)
for second in range(20):
    clock[0] += 1
    for sic in (1, 2):
        out.deliver("direct/air/cat48/radar/unknown/aircraft", {"_kind": "radar", "sac": 1, "sic": sic, "uid": f"1-{sic}-7", "lat_deg": 54.7, "alt_m": 9000.0,
                    "lon_deg": 25.3 + second * 0.00357, "speed_ms": 230.0, "heading_deg": 90.0})
assert {t["uid"] for t in sink.seen[-6:] if not t.get("_delete")} == {"1-1-7"}, sink.seen[-6:]
assert {t["uid"] for t in sink.seen[-6:] if t.get("_delete")} == {"1-2-7"}, sink.seen[-6:]      # drawn before the hold began: taken away
last = [t for t in sink.seen if not t.get("_delete")][-1]
assert last["also_reported_by"] == ["radar 1/2"], last
assert "zenoh" not in sys.modules
print("ok")
"""
    root = pathlib.Path(importlib.import_module("translator").__file__).resolve().parent
    done = subprocess.run([sys.executable, "-c", script], text=True, capture_output=True, env={"PYTHONPATH": f"{root}:{root}/control", "PATH": "/usr/bin:/bin"})
    assert done.returncode == 0 and "ok" in done.stdout, done.stderr
