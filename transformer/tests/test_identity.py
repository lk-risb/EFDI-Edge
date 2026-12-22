"""One aircraft, one marker, however its identifiers are written; and a placeholder is nobody's identifier."""
import json

import pytest

from layers.vendors.sitaware import sitaware_layer
from layers.vendors.tak import tak_layer
from protocols.vendors.random import identity

AT = {"lat_deg": 54.7, "lon_deg": 25.3, "_src": "x"}


@pytest.mark.parametrize("field, spellings, marker", [
    ("icao24", ["4ca7b1", "4CA7B1", " 4ca7b1 ", "0x4CA7B1", "4CA7B1h", "ICAO:4CA7B1", "icao24-4ca7b1", "4ca7b1\0"], "EFDI-ICAO-4CA7B1"),
    ("icao24", ["0a1234", "A1234", "0A1234"], "EFDI-ICAO-0A1234"),                       # a leading zero lost on the way
    ("mmsi", ["277123000", 277123000, " 277123000", 277123000.0, "MMSI 277123000"], "EFDI-MMSI-277123000"),
    ("mmsi", ["002771000", 2771000], "EFDI-MMSI-002771000"),                             # a coast station
])
def test_every_spelling_of_one_identifier_is_one_marker_in_both_c2s(field, spellings, marker):
    for value in spellings:
        track = {**AT, field: value}
        assert tak_layer._uid(track) == sitaware_layer._uid(track) == marker, value
        assert track[field] == value                                                     # naming a marker does not change the track


@pytest.mark.parametrize("value", ["000000", "FFFFFF", "~4ca7b1", 480123, 4951985, "LY-ABC", "4ca7b1ff", "", None, True, ["4ca7b1"]])
def test_what_is_not_clearly_an_address_is_never_used_as_one(value):
    track = identity.normalize({**AT, "icao24": value, "uid": "own-1"})
    assert not track.get("icao24") and tak_layer._uid(track) == "EFDI-UID-OWN-1"


def test_an_object_known_only_by_another_kind_of_address_keeps_one_marker():
    here, there = ({**AT, "icao24": "~4CA7B1", "lat_deg": lat} for lat in (54.7, 54.9))
    assert tak_layer._uid(here) == tak_layer._uid(there) == "EFDI-UID-NONICAO-4CA7B1"    # and never the marker of ICAO 4CA7B1


def test_names_are_compared_without_their_spelling_but_shown_as_they_came():
    assert len({identity.name_key(n) for n in ("LOT123", "lot 123", "LOT-123", "LOT0123", "LOT123__", "LOT123\0\0", "LOT123@@")}) == 1
    assert identity.name_key("LY-ABC") == identity.name_key("lyabc") and identity.name_key("LO123") != identity.name_key("LOT123")
    assert identity.normalize({"callsign": "Alpha One "})["callsign"] == "Alpha One"
    assert identity.normalize({"callsign": "john_"})["callsign"] == "john_"              # a TAK user
    assert identity.normalize({"icao24": "4ca7b1", "callsign": "LOT123__"})["callsign"] == "LOT123"


def test_a_squawk_is_four_octal_digits_or_nothing():
    assert [identity.squawk(v) for v in ("4512", 4512, "0021", 21, "21")] == ["4512", "4512", "0021", "0021", "0021"]
    assert [identity.squawk(v) for v in ("8512", "45123", "", None, True, "A021")] == [""] * 6


def test_a_decoder_that_writes_it_differently_publishes_the_clean_form():
    from types import SimpleNamespace
    from translator import engine
    wild = SimpleNamespace(decode=lambda data, origin: [(json.loads(data), {})])
    [(_, record)] = engine.process({"protocol": "x", "input": "{root}/raw/x/**", "output": "{root}/air/x"}, "r/raw/x/y",
                                   b'{"icao24": "ICAO 4CA7B1", "squawk": 21, "mmsi": 2771000}', "r", {}, wild)
    assert (record["icao24"], record["squawk"], record["mmsi"]) == ("4ca7b1", "0021", "002771000")


def test_an_mmsi_is_nine_digits_or_nothing():
    from protocols.vendors.random import identity
    for value, wanted in ((2655123, "002655123"), ("MMSI: 277123456", "277123456"), ("277123456.0", "277123456"), (0, ""), ("000000000", ""), (None, ""), (True, ""),
                          ("27712345x", ""), ("2771234567", "")):
        assert identity.mmsi(value) == wanted, value


def test_only_an_aircraft_loses_the_filler_of_its_call_sign():
    from protocols.vendors.random import identity
    assert identity.normalize({"icao24": "4ca7b1", "callsign": "LOT123__"})["callsign"] == "LOT123"
    assert identity.normalize({"squawk": "4512", "registration": " SP-LRA_@ "})["registration"] == "SP-LRA"
    assert identity.normalize({"callsign": "ALPHA_"})["callsign"] == "ALPHA_"
    assert identity.normalize({"callsign": "A\x00B\x07"})["callsign"] == "AB"
