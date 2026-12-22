"""items.read_record: one record by its table of items (ASTERIX part 1: fixed, extended with FX, repetitive, explicit length)."""

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from protocols.vendors.asterix.items import extended, own, read_record, repeated, EXPLICIT  # noqa: E402


def keep(name):
    return lambda track, raw: track.__setitem__(name, raw.hex())


def two_fields(track, data, pos):
    track["own"] = data[pos]
    return pos + 1 + data[pos]


ITEMS = ((2, keep("fixed")), (extended(1), keep("ext")), (repeated(3), keep("rep")), (EXPLICIT, keep("len")), (own, two_fields), None, (1, None), (repeated(2, head=2), keep("rep2")))


def test_every_kind_of_item_in_order():
    data = bytes.fromhex("fb80" "0102" "0304" "02aabbccddeeff" "03beef" "02ffff" "77" "0001cafe" "99")
    track = {}
    assert read_record(data, 0, ITEMS, track) == len(data) - 1                       # the last octet is the next record
    assert track == {"fixed": "0102", "ext": "0304", "rep": "02aabbccddeeff", "len": "03beef", "own": 2, "rep2": "0001cafe"}


@pytest.mark.parametrize("record,why", [
    ("8001", "cut fixed item"), ("4003", "extension without an end"), ("2002aabbcc", "fewer repetitions than counted"), ("1004be", "cut explicit item"),
    ("1000", "an explicit length counts itself"), ("04", "a spare item: its length is unknown"), ("0140", "an item past the table"), ("01", "FSPEC without an end"),
    ("0805", "own reader past the end"), ("", "nothing"),
])
def test_what_cannot_be_read_is_refused(record, why):
    with pytest.raises(ValueError):
        read_record(bytes.fromhex(record), 0, ITEMS, {})
