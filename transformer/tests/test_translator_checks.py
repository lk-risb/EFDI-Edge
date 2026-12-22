"""translator/checks.py (identical in EFDI-Gateway, EFDI-Edge and EFDI-Allies): duplicate checks are the operator's choice, default off."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "compose"))

from translator import checks  # noqa: E402

REC = {"icao24": "abc123", "callsign": "LOT123", "lat_deg": 54.0, "lon_deg": 25.0}
TWIN = {"callsign": "LOT123", "lat_deg": 54.1, "lon_deg": 25.0}


def test_nothing_is_hidden_unless_the_operator_chooses(monkeypatch):
    monkeypatch.delenv("TRANSLATOR_CHECKS", raising=False)
    stages, subs = checks.make_stages(["twin", "ghost"], "R", None, None)
    assert subs == []
    assert not stages["twin"](REC) and not stages["twin"](TWIN) and not stages["ghost"](dict(REC, icao24="abc122"))


def test_twin_and_ghost_when_chosen(monkeypatch):
    monkeypatch.setenv("TRANSLATOR_CHECKS", "twin,ghost")
    stages, _ = checks.make_stages(["twin", "ghost"], "R", None, None)
    assert not stages["twin"](REC) and stages["twin"](TWIN)                           # the same aircraft under a non-ICAO id
    assert not stages["ghost"](REC) and stages["ghost"](dict(REC, icao24="abc122"))   # a one-bit-flipped address
    assert not stages["ghost"](dict(REC, icao24="not-hex"))


def test_echo_and_unknown_choices_are_refused(monkeypatch):
    for bad in ("echo", "nonsense"):
        monkeypatch.setenv("TRANSLATOR_CHECKS", bad)
        with pytest.raises(ValueError):
            checks.make_stages(["twin"], "R", None, None)
    monkeypatch.delenv("TRANSLATOR_CHECKS")
    with pytest.raises(ValueError):
        checks.make_stages(["no_such_check"], "R", None, None)


def test_cap_inactive_follows_cap_active_only(monkeypatch):
    monkeypatch.delenv("CAP_ACTIVE_ONLY", raising=False)
    stages, _ = checks.make_stages(["cap_inactive"], "R", None, None)
    assert stages["cap_inactive"]({"cap_active": False}) and not stages["cap_inactive"]({"cap_active": True})
    monkeypatch.setenv("CAP_ACTIVE_ONLY", "0")
    stages, _ = checks.make_stages(["cap_inactive"], "R", None, None)
    assert not stages["cap_inactive"]({"cap_active": False})


def test_a_twin_of_another_side_or_height_is_another_object():
    """The gateway's copy of this filter had this check, this one did not: a partner's transformer could hide a real target."""
    keyed = {"callsign": "LTU123", "icao24": "4ca123", "lat_deg": 54.7, "lon_deg": 25.3, "geo_alt_m": 10000.0, "affiliation": "friendly"}
    other = {"callsign": "LTU123", "lat_deg": 54.71, "lon_deg": 25.31}
    for change, twin in (({}, True), ({"geo_alt_m": 10050.0}, True), ({"affiliation": "hostile"}, False), ({"geo_alt_m": 500.0}, False)):
        twins = checks.TwinFilter()
        assert not twins.is_twin(keyed, now=1.0)
        assert twins.is_twin({**other, **change}, now=2.0) is twin, change
