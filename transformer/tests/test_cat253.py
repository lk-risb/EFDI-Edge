"""CAT-253 remote station monitoring and control, edition 12.0, standard UAP of section 2.2. The bytes are written by hand from section 2."""

import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("control", ""):
    sys.path.insert(0, str(ROOT / sub))

from protocols.vendors.asterix.cat253 import decode_record, hints  # noqa: E402

NOON = "546000"                                                         # 070, 1/128 s
SEGMENTS = "0000" "03" "91" "0010" "02" "66"                            # 080: stale with data; then simulated, local, application bits 3
BLOCK = "000102030405060708090a0b0c0d0e0f"                              # 090, one block of 16 octets
FULL = ("fffe" "0709" "01" "02" "010203" "040506" "0023" "c8" "02" "0001" "0002" + NOON
        + "010203" "0201" + SEGMENTS + "01" + BLOCK + "04aabbcc" "02ee" "03abcd")
SHORT = "f8" "0709" "01" "01010203" "0023" "15"                         # an alive message
HEAD = "0709" "01" "01010203"


def decode(hex_):
    record, pos = decode_record(bytes.fromhex(hex_), 0)
    assert pos == len(hex_) // 2
    return record


def test_a_full_record():
    record = decode(FULL)
    assert json.loads(json.dumps(record)) == record
    assert (record["sac"], record["sic"], record["source_local_id"], record["source_application_id"]) == (7, 9, 1, 35)
    assert record["destinations"] == [{"sac": 1, "sic": 2, "local_id": 3}, {"sac": 4, "sic": 5, "local_id": 6}]
    assert (record["msg_type"], record["high_priority"], record["ack_required"]) == ("command_message", True, True)
    assert record["msg_sequence_ids"] == [1, 2] and record["tod_s"] == 43200.0
    assert (record["origin_sac"], record["origin_sic"], record["origin_local_id"]) == (1, 2, 3)
    assert (record["total_blocks"], record["block_number"]) == (2, 1)
    assert record["app_data_structure"] == [
        {"start_index": 0, "count": 3, "stale": True, "simulated": False, "local_control": False, "data_included": True, "application_bits": 0},
        {"start_index": 16, "count": 2, "stale": False, "simulated": True, "local_control": True, "data_included": False, "application_bits": 3}]
    assert record["app_data_hex"] == BLOCK and record["transparent_data_hex"] == "aabbcc"
    assert (record["sp_hex"], record["re_hex"]) == ("ee", "abcd")
    assert hints(record) == {"event": "message"}


def test_the_shortest_record():
    assert decode(SHORT) == {"sac": 7, "sic": 9, "source_local_id": 1, "destinations": [{"sac": 1, "sic": 2, "local_id": 3}],
                             "source_application_id": 35, "msg_type": "alive", "high_priority": False, "ack_required": False}


@pytest.mark.parametrize("record", [
    "f8" "070901" "01010203" "0002" "08" "010007",          # section 2.3 (ERCAMS), with 050: the standard UAP would read its first octets
    "f0" "0709" "0023" "010102" "04aabbcc",                 # section 2.4: no message type where the standard UAP wants one
    "f0" + HEAD + "0023",                                   # a compulsory item is missing
    "f8" + HEAD + "0023" "00",                              # no such message type
    "f8" + HEAD + "0023" "16",
    "f8" "0709" "01" "00" "0023" "15",                      # no destination
    "f910" + HEAD + "0023" "08" "01" + "00" * 16,           # 090 without 080
    "f9010180" + HEAD + "0023" "15" "00",                   # a third FSPEC octet
])
def test_a_record_that_does_not_fit_the_standard_uap_is_refused(record):
    with pytest.raises(ValueError):
        decode_record(bytes.fromhex(record), 0)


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
    vector = json.loads((ROOT / "tests/vectors/cat253/full-report.json").read_text())
    block = bytes.fromhex(vector["input_hex"])
    assert block[0] == 253 and int.from_bytes(block[1:3], "big") == len(block)
    record, pos = decode_record(block, 3)
    assert pos == len(block) and {key: record[key] for key in vector["expect"][0]["record"]} == vector["expect"][0]["record"]
