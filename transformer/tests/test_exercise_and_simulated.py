"""What is not real, and what only plays the enemy, says so in its name on the map; a suspected enemy is red."""
import pytest

from layers.vendors.sitaware import sitaware_layer
from layers.vendors.tak import tak_layer
from protocols.vendors.stanag import stanag
from protocols.vendors.tak import cot

PLOT = {"uid": "R1-7", "lat_deg": 55.0, "lon_deg": 24.0, "track_num": 7, "ts_unix": 1.0}


def _event(kind: str) -> bytes:
    return ('<event version="2.0" uid="u1" type="{}" how="h-g-i-g-o" time="2026-12-22T00:00:00Z" start="2026-12-22T00:00:00Z" stale="2099-12-22T00:10:00Z">'
            '<point lat="55" lon="24" hae="0" ce="10" le="10"/><detail><contact callsign="Bravo"/></detail></event>'.format(kind)).encode()


@pytest.mark.parametrize("letter,side,exercise", [("s", "hostile", False), ("h", "hostile", False), ("j", "hostile", True), ("k", "hostile", True), ("a", "friendly", False),
                                                  ("f", "friendly", False), ("n", "neutral", False), ("u", "unknown", False), ("p", "unknown", False)])
def test_the_side_a_tak_user_gave_is_kept(letter, side, exercise):
    """CoT letters: s suspect, a assumed friend, j joker and k faker (our own playing the enemy), p pending."""
    [(record, hints)] = cot.decode(_event("a-{}-G-U-C".format(letter)), "x")
    assert hints["affiliation"] == side and bool(record.get("exercise")) is exercise


@pytest.mark.parametrize("name", [tak_layer._callsign, sitaware_layer._callsign])
def test_the_name_on_the_map_says_what_is_not_real(name):
    assert name(PLOT, "R1-7") == "TRK-7"
    assert name({**PLOT, "simulated": True}, "R1-7") == "SIM TRK-7"
    assert name({**PLOT, "test_target": True}, "R1-7") == "SIM TRK-7"
    assert name({**PLOT, "exercise": True}, "R1-7") == "EXERCISE TRK-7"
    assert name({**PLOT, "exercise": True, "simulated": True}, "R1-7") == "SIM TRK-7"
    assert name({"name": "SIM 12", "simulated": True}, "x") == "SIM 12", "a source that wrote it already does not get it twice"
    assert name({"name": "SIM-XX-3", "simulated": True}, "x") == "SIM-XX-3"
    assert name({"name": "Simba", "simulated": True}, "x") == "SIM Simba"


def test_the_marker_itself_carries_it_in_both_systems():
    joker = {**PLOT, "exercise": True}
    assert 'callsign="EXERCISE TRK-7"' in tak_layer.track_to_cot(joker, "a-h-G") and "[EXERCISE" in tak_layer.track_to_cot(joker, "a-h-G")
    simulated = {**PLOT, "simulated": True}
    assert "SIM TRK-7" in str(sitaware_layer.track_to_nvg_item(simulated, "SHGP------*****"))


def test_link16_tells_an_exercise_from_a_simulation():
    """Bits 20-21 of a J3.2: 1 is a real aircraft in an exercise, 2 a simulated one."""
    def track(value):
        pdu = bytearray(stanag._5516_encode_jreap([("J3.2", {"track_num": 7, "affiliation": "hostile", "lat_deg": 54.7, "lon_deg": 25.3})]))
        pdu[4 + 20 // 8] = pdu[4 + 20 // 8] & ~0x0C | value << 2
        return stanag.new_decoder({"variant": "5516"}).decode(bytes(pdu), "x")[0][0]
    live, exercise, simulated = track(0), track(1), track(2)
    assert not live.get("exercise") and not live.get("simulated")
    assert exercise.get("exercise") and not exercise.get("simulated")
    assert simulated.get("simulated") and not simulated.get("exercise")
