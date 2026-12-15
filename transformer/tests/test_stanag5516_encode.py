"""Link 16 J-series encoder (JREAP-C): what we encode, the existing word decoders read back."""

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/protocols"):
    sys.path.insert(0, os.fspath(ROOT / sub))

from protocols.vendors.stanag import stanag  # noqa: E402

TRACK = {"track_num": 2750, "affiliation": "hostile", "lat_deg": 54.687157, "lon_deg": 25.279652, "alt_baro_ft": 36000, "speed_ms": 231.5, "heading_deg": 271.0}


def decode_pdu(pdu):
    pdu_type, seq, payload = stanag._5516_parse_jreap_header(pdu)
    assert pdu_type == 0x01
    words = stanag._5516_extract_words(payload)
    out = []
    i = 0
    while i < len(words):
        jnum, sub = stanag._5516_word_label(stanag._5516_BitReader(words[i]))
        msg_type = stanag._5516_LABEL[(jnum, sub)]
        out.append((msg_type, seq, stanag._5516_MSG_DECODER[msg_type](words[i:i + 3])))
        i += 3
    return out


def test_air_track_roundtrip():
    [(msg_type, seq, out)] = decode_pdu(stanag._5516_encode_jreap([("J3.2", TRACK)], seq=77))
    assert (msg_type, seq, out["track_num"], out["affiliation"]) == ("J3.2", 77, 2750, "hostile")
    assert abs(out["lat_deg"] - 54.687157) < 1e-4 and abs(out["lon_deg"] - 25.279652) < 1e-4 and out["alt_baro_ft"] == 36000
    assert abs(out["speed_ms"] - 231.5) < 0.6 and abs(out["heading_deg"] - 271.0) < 0.2


def test_ppli_surface_land_and_several_messages_in_one_pdu():
    pdu = stanag._5516_encode_jreap([("J2.2", {**TRACK, "track_num": 301, "lon_deg": -70.25, "alt_baro_ft": 1000}), ("J3.5", {**TRACK, "affiliation": "friendly", "lat_deg": -33.5}),
                                     ("J3.7", {**TRACK, "affiliation": "neutral"})])
    first, second, third = decode_pdu(pdu)
    assert first[0] == "J2.2" and first[2]["track_num"] == 301 and first[2]["affiliation"] == "friendly" and abs(first[2]["lon_deg"] + 70.25) < 1e-4
    assert second[0] == "J3.5" and second[2]["domain"] == "sea" and abs(second[2]["lat_deg"] + 33.5) < 1e-4 and second[2]["affiliation"] == "friendly"
    assert third[0] == "J3.7" and third[2]["domain"] == "land" and third[2]["affiliation"] == "neutral"


def test_the_ppli_altitude_field_is_ten_bits_so_a_cruise_level_is_refused():
    # The decoder's own J2.2 layout gives 10 bits at 100 ft per bit from -100000 ft, so it tops out at 2300 ft: a layout to check against MIL-STD-6016.
    assert stanag._5516_encode_jreap([("J2.2", TRACK)]) is None


def test_refusals():
    for bad in ({}, {**TRACK, "lat_deg": 95.0}, {**TRACK, "track_num": 5000}, {**TRACK, "alt_baro_ft": 900000}):
        assert stanag._5516_encode_jreap([("J3.2", bad)]) is None
    assert stanag._5516_encode_jreap([("J9.9", TRACK)]) is None and stanag._5516_encode_jreap([]) is None
