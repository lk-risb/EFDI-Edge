"""CAT-153 MADAP special purpose message, plan server interface edition 3.0. The bytes are written by hand from section 4.3."""

import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("control", ""):
    sys.path.insert(0, str(ROOT / sub))

from protocols.vendors.asterix.cat153 import decode_record, hints  # noqa: E402

FULL = "f8" "0102" "0709" "01" "03" "414243"
SHORT = "40" "0709"


def decode(hex_):
    record, pos = decode_record(bytes.fromhex(hex_), 0)
    assert pos == len(hex_) // 2
    return record


def test_a_full_record():
    record = decode(FULL)
    assert record == {"dest_centre": 1, "dest_workstation": 2, "source_centre": 7, "source_workstation": 9, "sac": 7, "sic": 9,
                      "special_contents_type": 1, "special_contents_length": 3, "special_contents_hex": "414243"}
    assert hints(record) == {"event": "message"}


def test_the_shortest_record_and_empty_contents():
    assert decode(SHORT) == {"source_centre": 7, "source_workstation": 9, "sac": 7, "sic": 9}
    assert decode("18" "00") == {"special_contents_length": 0}


@pytest.mark.parametrize("code", ["00", "08"])
def test_an_unused_or_unknown_type_is_left_out(code):
    assert decode("20" + code) == {}


def test_contents_without_a_length_are_refused():
    with pytest.raises(ValueError):
        decode("08" "414243")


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
    vector = json.loads((ROOT / "tests/vectors/cat153/full-report.json").read_text())
    block = bytes.fromhex(vector["input_hex"])
    assert block[0] == 153 and int.from_bytes(block[1:3], "big") == len(block)
    record, pos = decode_record(block, 3)
    assert pos == len(block) and {key: record[key] for key in vector["expect"][0]["record"]} == vector["expect"][0]["record"]
