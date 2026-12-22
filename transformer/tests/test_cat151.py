"""CAT-151 MADAP association messages, plan server interface edition 3.0. The bytes are written by hand from section 4.1.6."""

import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("control", ""):
    sys.path.insert(0, str(ROOT / sub))

from protocols.vendors.asterix.cat151 import decode_record, hints  # noqa: E402

HEAD = "0102" "0709"                                                    # 010 centre 1, workstation 2; 020 centre 7, workstation 9
FULL = "fe" + HEAD + "04" "1234" + b"1200".hex() + b"ABC123 ".hex() + "05" + b"NO ID".hex()
SHORT = "40" "0709"


def decode(hex_):
    record, pos = decode_record(bytes.fromhex(hex_), 0)
    assert pos == len(hex_) // 2
    return record


def test_a_full_record():
    record = decode(FULL)
    assert record == {"dest_centre": 1, "dest_workstation": 2, "source_centre": 7, "source_workstation": 9, "sac": 7, "sic": 9,
                      "msg_type": "negative_acknowledgement", "association_id": 0x1234, "squawk": "1200", "callsign": "ABC123", "error_text": "NO ID"}
    assert hints(record) == {"event": "message"}


def test_the_shortest_record():
    assert decode(SHORT) == {"source_centre": 7, "source_workstation": 9, "sac": 7, "sic": 9}


def test_unknown_codes_leave_fields_out():
    record = decode("3e" "09" "0001" + b"zzzz".hex() + "00" * 7 + "00")
    assert record == {"association_id": 1}


def test_an_error_text_that_is_no_text_is_given_as_hex():
    assert decode("02" "05" + b"NO\nID".hex()) == {"error_text": "4e4f0a4944"}


def test_a_spare_item_is_refused():
    with pytest.raises(ValueError):
        decode("01" "80")


def test_several_records_follow_each_other():
    data, pos, records = bytes.fromhex(FULL + SHORT + FULL), 0, []
    while pos < len(data):
        record, pos = decode_record(data, pos)
        records.append(record)
    assert len(records) == 3 and records[0] == records[2] and pos == len(data)


@pytest.mark.parametrize("cut", range(1, len(bytes.fromhex(FULL))))
def test_a_cut_record_is_refused(cut):
    with pytest.raises(ValueError):
        decode_record(bytes.fromhex(FULL)[:cut], 0)


def test_the_vector_file():
    vector = json.loads((ROOT / "tests/vectors/cat151/full-report.json").read_text())
    block = bytes.fromhex(vector["input_hex"])
    assert block[0] == 151 and int.from_bytes(block[1:3], "big") == len(block)
    record, pos = decode_record(block, 3)
    assert pos == len(block) and {key: record[key] for key in vector["expect"][0]["record"]} == vector["expect"][0]["record"]
