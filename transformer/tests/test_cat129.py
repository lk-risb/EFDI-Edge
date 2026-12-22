"""CAT-129 UAS Identification Reports, edition 1.2 (12 June 2019): what a drone says of itself. The bytes are written by hand from the item
descriptions and the UAP (table 2) of EUROCONTROL-SPEC-0149-29, not by an encoder of ours."""

import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("control", ""):
    sys.path.insert(0, str(ROOT / sub))

from protocols.vendors.asterix.cat import new_decoder  # noqa: E402

HEAD = "0709"                                   # 010 SAC 7, SIC 9
MAKER, MODEL = b"ABC".hex(), b"X1 ".hex()       # 020, 030
SERIAL = b"  SN-0012345".hex()                  # 040, twelve characters
COUNTRY = b"LT".hex()                           # 050, ISO 3166-1 alpha 2
NOON = (43200 * 128).to_bytes(3, "big").hex()   # 070, 1/128 s
PLACE = (1 << 28).to_bytes(4, "big").hex() + (-(1 << 29)).to_bytes(4, "big", signed=True).hex()      # 080, 180/2^30 degrees: 45 N, 90 W
AMSL, AGL = (1234).to_bytes(3, "big").hex(), (-15).to_bytes(3, "big", signed=True).hex()              # 090 123.4 m, 100 -1.5 m
GSA, RISK = "000a", "%02x" % (2 << 6 | 1 << 4 | 3)                                                    # 110 10 m CEP; 120 specific, ARC 2, AEC 3
SPECIAL = "04414243"                            # SP, its first octet counts itself
SPEED = ((300 << 20) | (-400 & 0xFFFFF)).to_bytes(5, "big").hex()                                     # 185: 3 m/s east, 4 m/s south
CLIMB = (-250 & 0xFFFFF).to_bytes(3, "big").hex()                                                     # 220: 2.5 m/s down, four spare bits zero


def block(*records):
    body = bytes.fromhex("".join(records))
    return bytes([129]) + (len(body) + 3).to_bytes(2, "big") + body


def decode(*records):
    return new_decoder({"category": "129"}).decode(block(*records), "test")


FULL = "ffff80" + HEAD + "0102" + MAKER + MODEL + SERIAL + COUNTRY + NOON + PLACE + AMSL + AGL + GSA + RISK + SPECIAL + SPEED + CLIMB
SHORT = "8f80" + HEAD + SERIAL + COUNTRY + NOON + PLACE       # serial number, no height


def test_a_full_report():
    [(track, hints)] = decode(FULL)
    assert track["lat_deg"] == 45.0 and track["lon_deg"] == -90.0 and track["tod_s"] == 43200.0
    assert (track["sac"], track["sic"], track["dest_sac"], track["dest_sic"]) == (7, 9, 1, 2)
    assert (track["uas_manufacturer"], track["uas_model"], track["uas_serial"], track["uas_registration_country"]) == ("ABC", "X1", "SN-0012345", "LT")
    assert track["alt_m"] == 123.4 and track["alt_agl_m"] == -1.5
    assert track["speed_ms"] == 5.0 and track["heading_deg"] == pytest.approx(143.13, abs=.01) and track["vertical_rate_ms"] == -2.5
    assert track["gnss_cep50_m"] == 10 and track["position_accuracy_m"] == pytest.approx(20.8, abs=.05)          # 95 % radius = 2.079 x CEP
    assert (track["uas_category"], track["air_risk_class"], track["airspace_encounter_category"]) == ("specific", 2, 3)
    assert "geo_alt_m" not in track                      # above sea level, not above the ellipsoid
    assert track["target_type"] == "uas" and track["uid"] == "UAS-LT-ABC-X1-SN-0012345" and track["callsign"] == "SN-0012345"
    assert hints["event"] == "track" and hints["source"] == "007-009"


def test_the_shortest_reports_and_several_in_one_block():
    tracks = [track for track, _ in decode(SHORT, SHORT.replace(SERIAL, b"OTHER-000001".hex()))]
    assert [t["uid"] for t in tracks] == ["UAS-LT-SN-0012345", "UAS-LT-OTHER-000001"]
    assert not {"alt_m", "alt_agl_m", "speed_ms", "position_accuracy_m", "uas_category"} & set(tracks[0])


def test_a_drone_without_a_serial_number_gets_no_common_name():
    """The receiver's number is no name: two such drones would be one marker."""
    [(track, _)] = decode("8780" + HEAD + COUNTRY + NOON + PLACE)
    assert "uid" not in track and "callsign" not in track


def test_unknown_accuracy_is_not_a_perfect_one():
    [(track, _)] = decode("8f90" + HEAD + SERIAL + COUNTRY + NOON + PLACE + "0000")
    assert "position_accuracy_m" not in track and "gnss_cep50_m" not in track


def test_a_serial_number_that_is_no_text_is_given_as_hex():
    [(track, _)] = decode(SHORT.replace(SERIAL, "0102030405060708090a0bff"))
    assert track["uas_serial"] == "0102030405060708090a0bff"


@pytest.mark.parametrize("cut", range(1, len(bytes.fromhex(FULL))))
def test_a_cut_record_never_gives_a_wrong_place(cut):
    for track, _ in decode(FULL[:cut * 2]):
        assert (track["lat_deg"], track["lon_deg"]) == (45.0, -90.0)


def test_a_place_outside_the_earth_is_refused():
    assert decode(SHORT.replace(PLACE, (1 << 30).to_bytes(4, "big").hex() + "00000000")) == []


def test_both_c2s_draw_a_drone_of_unknown_side_and_name_it():
    from layers.vendors.sitaware import sitaware_layer
    from layers.vendors.tak import tak_layer
    route = next(r for r in json.loads((ROOT / "protocols/vendors/asterix/cat.route.json").read_text())["routes"] if r["name"] == "cat129")
    output = route["outputs"]["track"]
    assert output["key"] == "{root}/air/{source}/remote_id/unknown/uav" and output.get("kind") is None      # no kind: drawn, never joined to a radar track by place
    [(track, _)] = decode(FULL)
    assert tak_layer._TOPIC_COT["air/*/*/unknown/**"][0](track) == "a-u-A-M-F-Q" and sitaware_layer._unknown_air_sidc(track) == "SUAPMFQ---*****"
    xml = tak_layer.track_to_cot(dict(track), "a-u-A-M-F-Q")
    for text in ("EFDI-UID-UAS-LT-ABC-X1-SN-0012345", 'hae="123.4"', "SN-0012345", "LT", "-1.5 m"):
        assert text in xml, text
