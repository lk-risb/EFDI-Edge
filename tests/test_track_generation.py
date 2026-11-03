"""A radar track number that comes back after a gap or a jump is a new target and gets a new identity; everything else is left alone."""

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "compose"))

from protocols.vendors.random import track_generation as tg  # noqa: E402


def trk(t, lat=54.0, lon=25.0, num=77, **extra):
    return {"track_num": num, "sac": 1, "sic": 2, "lat_deg": lat, "lon_deg": lon, "_ts": t, **extra}


def setup_function():
    tg._STATE.clear()


def test_a_following_track_keeps_generation_zero_and_its_old_identity():
    for i in range(5):
        out = tg.stamp(trk(100 + i * 5, lat=54.0 + i * 0.0005))
    assert out["track_generation"] == 0 and out["uid"] == "1-2-77"       # the radar's SAC/SIC is part of the identity


def test_the_number_coming_back_after_a_gap_is_a_new_target():
    tg.stamp(trk(100)); tg.stamp(trk(105))
    out = tg.stamp(trk(105 + tg.GAP_S + 1))
    assert out["track_generation"] == 1 and out["uid"] == "1-2-77-g1"


def test_a_jump_no_aircraft_could_make_is_a_new_target_even_without_a_gap():
    tg.stamp(trk(100)); out = tg.stamp(trk(105, lat=55.0))      # 111 km in 5 s
    assert out["track_generation"] == 1
    assert tg.stamp(trk(110, lat=55.0002))["track_generation"] == 1    # and it then follows its own generation


def test_two_radars_with_the_same_number_are_not_confused_and_strong_identities_are_untouched():
    tg.stamp(trk(100)); other = trk(106, lat=57.0); other["sac"] = 9
    assert tg.stamp(other)["track_generation"] == 0
    air = tg.stamp(trk(100, icao24="4ABCDE")); air2 = tg.stamp(trk(500, lat=10.0, icao24="4ABCDE"))
    assert "track_generation" not in air and "track_generation" not in air2


def test_the_same_number_from_two_radars_gets_two_keys_and_unknown_radar_keeps_its_old_identity():
    a, b = tg.stamp(trk(100)), tg.stamp({**trk(100), "sac": 9})
    assert a["uid"] != b["uid"]
    anonymous = tg.stamp({"track_num": 5, "lat_deg": 1.0, "lon_deg": 1.0, "_ts": 1.0})
    assert "uid" not in anonymous


def test_a_late_report_does_not_move_the_state():
    tg.stamp(trk(100)); tg.stamp(trk(110))
    assert tg.stamp(trk(105))["track_generation"] == 0
    assert tg.stamp(trk(115))["track_generation"] == 0
