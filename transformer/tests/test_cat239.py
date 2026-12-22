"""CAT-239 FOD Detection Alert Reports, edition 1.0: foreign object debris on a runway. The bytes are written by hand from the item descriptions
and the UAP (table 3) of EUROCONTROL-SPEC-0149-26, not by an encoder of ours."""

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("control", ""):
    sys.path.insert(0, str(ROOT / sub))

from protocols.vendors.asterix.cat239 import decode_record, hints  # noqa: E402


def noon(seconds=0):
    return ((43200 + seconds) * 128).to_bytes(3, "big").hex()


PLACE = (1 << 21).to_bytes(3, "big").hex() + (-(1 << 22)).to_bytes(3, "big", signed=True).hex()      # 180/2^23 degrees: 45 N, 90 W
SOURCE = "".join("%02x" % (ord(c) << 1 | 1) for c in "ABC12") + "%02x" % (ord("3") << 1)              # 170: seven bits and FX
ALERT = "ffd0" "0709" "01" "002a" + noon() + PLACE + "1e05" + noon(-60) + "02030c" + SOURCE + "03abcd"   # FRN 1..9 and 11
END = "f120" "0709" "02" "002a" + noon() + noon(30)                                                     # FRN 1..4 and 10


def decode(record):
    data = bytes.fromhex(record)
    track, pos = decode_record(data, 0)
    assert pos == len(data)
    return track


def test_an_alert():
    track = decode(ALERT)
    assert track == {"sac": 7, "sic": 9, "message_type": "fod_alert", "alert_id": 42, "uid": "FOD-007-009-42", "tod_s": 43200.0,
                     "lat_deg": 45.0, "lon_deg": -90.0, "target_length_m": 0.3, "target_width_m": 0.05, "first_detected_tod_s": 43140.0,
                     "fod_codes": [3, 12], "potential_source": "ABC123", "special_purpose_hex": "abcd"}
    assert hints(track) == {"event": "alert"}


def test_a_termination_takes_the_alert_away():
    track = decode(END)
    assert track == {"sac": 7, "sic": 9, "message_type": "fod_alert_termination", "alert_id": 42, "uid": "FOD-007-009-42", "tod_s": 43200.0,
                     "terminated_tod_s": 43230.0, "_delete": True}
    assert hints(track) == {"event": "alert"}


def test_the_shortest_record_and_two_records_one_after_the_other():
    assert decode("80" "0709") == {"sac": 7, "sic": 9}
    data = bytes.fromhex(ALERT + END)
    first, pos = decode_record(data, 0)
    second, end = decode_record(data, pos)
    assert first["message_type"] == "fod_alert" and second["_delete"] is True and end == len(data)


def test_no_name_without_both_source_and_alert_number():
    assert "uid" not in decode("20" "002a") and "uid" not in decode("80" "0709")


def test_unknown_codes_are_left_out():
    assert decode("c0" "0709" "03") == {"sac": 7, "sic": 9}
    assert decode("8180" "0709" "0100") == {"sac": 7, "sic": 9}                          # code 0 is not a characterisation
    assert decode("8140" "0709" "00") == {"sac": 7, "sic": 9}                            # an identity of one null
    assert decode("88" "0709" + "7fffff000000") == {"sac": 7, "sic": 9}   # latitude above 90


@pytest.mark.parametrize("cut", range(len(bytes.fromhex(ALERT))))
def test_a_cut_record_is_refused(cut):
    with pytest.raises(ValueError):
        decode_record(bytes.fromhex(ALERT)[:cut], 0)


def test_a_spare_item_is_refused():
    with pytest.raises(ValueError):
        decode_record(bytes.fromhex("8108" "0709" "00"), 0)
