"""CAT-204 Recognised Air Picture, edition 1.0 (V1.0/02.04.2012). The bytes are written by hand from the item descriptions and the UAP, not by
an encoder of ours."""

import json
import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("control", ""):
    sys.path.insert(0, str(ROOT / sub))

from protocols.vendors.asterix import cat204  # noqa: E402

LAT_LON = "10000000" + "e0000000"               # 020, 180/2^30 degrees: 45 N, 90 W
NTN = "08494c"                                  # 001: A B 1 2 3 = 01000 01001 001 010 011 00
NTN_INT = 135763                                # the same 19 bits as a number
NOON = (8683200 * 1000000).to_bytes(8, "big").hex()      # 280: day 100 after 1970, 12:00


def chars(text):
    """Eight ICAO 6-bit characters: A = 1, digits from 48, space 32."""
    value = 0
    for c in text.ljust(8):
        value = value << 6 | (ord(c) - 64 if c.isalpha() else ord(c))
    return value.to_bytes(6, "big").hex()


def record(items):
    """FSPEC (seven FRNs and FX per octet) and the items in FRN order."""
    octets = [0] * ((max(items) + 6) // 7)
    for frn in items:
        octets[(frn - 1) // 7] |= 0x80 >> (frn - 1) % 7
    spec = bytes([o | 1 for o in octets[:-1]] + octets[-1:])
    return spec.hex() + "".join(items[frn] for frn in sorted(items))


ENGAGEMENT = ((2 << 92) | (1 << 91) | (int.from_bytes(b"AB123\0\0\0\0", "big") << 16) | (2 << 8) | 1).to_bytes(12, "big").hex()
SPEED = ((1 << 61) | (1 << 60) | (40 << 44) | (8 << 32) | (16384 << 16) | 2500).to_bytes(8, "big").hex()

FULL = {
    1: "0709",                                  # 010
    2: "010102",                                # 012, one destination
    3: "0793",                                  # 000 = 1939, not a listed code
    4: NTN,                                     # 001
    5: "80060000002a",                          # 700 acknowledgement of a manual track creation, order 42
    6: "0fa0",                                  # 003 = 4000
    7: "02",                                    # 260 cyclic update
    8: NOON,                                    # 280
    9: LAT_LON,                                 # 020
    10: "0c",                                   # 030
    11: SPEED,                                  # 060: descending 5 m/s, Mach 0.8, 090 degrees, 250 m/s
    12: "0003",                                 # 070 friend
    13: "02",                                   # 080 air
    14: "000003e8",                             # 040 1000 m
    15: "fff8" + "".join("%02x" % n for n in range(4, 16)),     # 291, all twelve ages: 1 s to 3.75 s
    16: "0190",                                 # 050 400 x 25 ft
    17: "89",                                   # 081 self reported, PPLI
    18: "02",                                   # 082 auto
    19: "01",                                   # 083 active
    20: "030004",                               # 084 equal: 4
    21: "1f",                                   # 090 mode 1 = 73
    22: "0fff",                                 # 091 mode 2 = 7777
    23: "0e07",                                 # 092 mode 3 = 7007
    24: "03",                                   # 093 valid response
    25: "fe" + "e1" + "04d20506" + "200000c00000" + "4190" + "0ed1" + "fffe" + "15",       # 094, seven subfields
    26: "fe" + "4a1b2c" + chars("ABC123") + "24d5" + "30800000000000" + "200000c00000" + "0640" + "01" + "0102030405060744",   # 101
    27: "f8" + "0107130001" + "1f",             # 130
    28: "09ffefff",                             # 170
    29: "01" + ENGAGEMENT,                      # 620
    30: "40" + chars("XYZ9"),                   # 245
    31: "020708090a",                           # 630
    32: "05",                                   # 690
    33: "021405",                               # 085 between 5 and 20 km
    34: "0117" + "2000" + "4000" + "2000" + "fc00" + "1000",    # 400
    35: "01",                                   # 710
    36: "b0",                                   # 720
    37: "08494d" + "000a70",                    # 730, two numbers
    38: "0304",                                 # 740
}
SHORT = {1: "0709", 9: LAT_LON}
TRACK = {1: "0709", 4: NTN, 9: LAT_LON, 12: "0003", 13: "02"}


def decode(items):
    data = bytes.fromhex(record(items) if isinstance(items, dict) else items)
    track, pos = cat204.decode_record(data, 0)
    assert pos == len(data)
    return track, cat204.hints(track)


def test_a_record_with_every_item():
    t, hints = decode(FULL)
    assert record(FULL).startswith("ffffffffffe0")
    assert (t["sac"], t["sic"], t["destinations"]) == (7, 9, [{"sac": 1, "sic": 2}])
    assert t["message_type_code"] == 1939 and "message_type" not in t
    assert (t["nato_track_num"], t["track_num"], t["uid"]) == ("AB123", NTN_INT, "LINK16-TN-135763")
    assert (t["order_is_ack"], t["order_type"], t["order_id"]) == (True, "manual_track_creation", 42)
    assert (t["rap_object_id"], t["object_status"], t["tod_s"], t["update_time_unix_s"]) == (4000, "cyclic_update", 43200.0, 8683200.0)
    assert (t["lat_deg"], t["lon_deg"], t["track_quality"], t["alt_m"], t["alt_baro_ft"]) == (45.0, -90.0, 12, 1000, 10000)
    assert (t["vertical_rate_ms"], t["mach"], t["heading_deg"], t["speed_ms"]) == (-5.0, 0.8, 90.0, 250.0)
    assert (t["identity"], t["primary_identity"], t["affiliation"]) == ("friend", "friend", "friendly") and "exercise" not in t
    assert (t["environment"], t["environment_code"]) == ("air", 2)
    assert t["track_ages_s"] == {"update": 1.0, "amsl": 1.25, "iff1": 1.5, "iff2": 1.75, "iff3": 2.0, "iff4": 2.25, "iffc": 2.5,
                                 "com": 2.75, "acas": 3.0, "position": 3.25, "geo_alt": 3.5, "mb": 3.75}
    assert (t["self_reported_position"], t["object_type"], t["track_mode"], t["detection_kind"]) == (True, "ppli", "auto", "active")
    assert (t["strength_min"], t["strength_max"], t["size_min_km"], t["size_max_km"]) == (4, 4, 5, 20)
    assert (t["mode1"], t["mode2"], t["squawk"], t["iff4"]) == ("73", "7777", "7007", "valid_response")
    assert t["mode5_interrogation"] and t["mode5_id_reply"] and t["mode5_data_reply"] and t["mode5_x_pulse"] and not t["mode5_m1"]
    assert (t["mode5_pin"], t["mode5_nat"], t["mode5_mis"], t["mode5_lat_deg"], t["mode5_lon_deg"]) == (1234, 5, 6, 45.0, -90.0)
    assert (t["mode5_gnss_alt_ft"], t["mode5_gnss_alt_res_ft"], t["mode1_extended"], t["mode5_time_offset_s"]) == (10000, 25, "7321", -0.000002)
    assert t["mode5_x_pulses"] == ["mode5", "mode3a", "mode1"]
    assert (t["icao24"], t["callsign"], t["com_capability"]) == ("4a1b2c", "ABC123", 1)
    assert (t["flight_status"], t["on_ground"]) == ("no_alert_on_ground", True)
    assert t["specific_service_capable"] and t["altitude_25ft"] and not t["aircraft_id_capable"]
    assert (t["bds10_bit16"], t["bds10_bits_37_40"], t["acas_ra_active"], t["acas_report_hex"]) == (1, 5, True, "30800000000000")
    assert (t["aircraft_lat_deg"], t["aircraft_lon_deg"], t["geo_alt_m"]) == (45.0, -90.0, 3048.0)
    assert t["mode_s_mb_data"] == [{"bds": "4,4", "data": "01020304050607"}]
    assert (t["platform_confidence"], t["platform_activity_code"], t["platform_type_code"]) == ("certain", 7, 19)
    assert (t["specific_type_code"], t["nationality_code"]) == (1, 31)
    assert t["iff_no_reply"] == ["iffc", "iff1"] and t["field_monitor"] == "field_monitor"
    assert t["c2"] and t["jammed"] and t["emergency"] and t["special_interest"] and t["spi"] and t["force_tell"] and t["simulated"]
    assert (t["engagement_control"], t["ppli_sif"], t["ppli_track_number"]) == ("inhibit", "iff1_iff2_iff3", True)
    assert t["engagements"] == [{"environment": "air", "role": "target", "type": "track", "track_number": "AB123", "status": "firing",
                                 "weapon": "surface_to_air_missile"}]
    assert t["callsign_source"] == "aircraft" and t["target_identification"] == "XYZ9" and t["target_identification_source"] == "flight_plan"
    assert t["sensors"] == [{"sac": 7, "sic": 8}, {"sac": 9, "sic": 10}] and t["resource_availability"] == "assigned_and_available"
    assert (t["strobe_simulated"], t["strobe_type"], t["strobe_origin"], t["strobe_accuracy_code"]) == (True, "fix", "position", 7)
    assert (t["strobe_range_km"], t["strobe_bearing_deg"], t["strobe_width_deg"]) == (62.5, 90.0, 45.0)
    assert (t["strobe_rate_degs"], t["strobe_elevation_deg"]) == (-11.25, 22.5)
    assert t["acknowledgement"] == "acknowledge_receipt"
    assert t["track_filter"] == {"stop": True, "suppress": False, "by_ntn": True, "by_identity": True, "raid_tape_target": False}
    assert t["ntn_specified"] == ["AB123", "01234"] and (t["relayed_sac"], t["relayed_sic"]) == (3, 4)
    json.dumps(t)
    assert hints == {"event": "message"}                 # it carries an order


def test_the_shortest_records_and_several_in_one_block():
    t, hints = decode(SHORT)
    assert hints == {"event": "track", "domain": "air", "affil": "unknown", "entity": "aircraft"}
    assert not {"uid", "track_num", "affiliation", "identity", "exercise", "environment", "tod_s", "_delete"} & set(t)
    data, pos, seen = bytes.fromhex(record(SHORT) + record(TRACK)), 0, []
    while pos < len(data):
        one, pos = cat204.decode_record(data, pos)
        seen.append(one.get("uid"))
    assert seen == [None, "LINK16-TN-135763"]


def test_the_number_of_the_document_object_and_track_number_zero():
    assert decode({**SHORT, 6: "0005"})[0]["track_num"] == 5                    # no NATO number: the internal object id
    t, _ = decode({**SHORT, 4: "000000"})
    assert not {"uid", "track_num", "nato_track_num"} & set(t)
    assert "uid" not in decode({**SHORT, 6: "0005"})[0] and "rap_object_id" not in decode({**SHORT, 6: "0fa1"})[0]


# main identity -> (word, side)
MAIN = {0: ("pending", "unknown"), 1: ("unknown", "unknown"), 2: ("assumed_friend", "friendly"), 3: ("friend", "friendly"),
        4: ("neutral", "neutral"), 5: ("suspect", "hostile"), 6: ("hostile", "hostile")}
EXER = {None: None, 0: "00000000", 1: "00001000", 2: "00002000", 3: "00003000"}          # 170, bits 14/13


def identity(main, exercise_byte=0, exer=None):
    items = {**TRACK, 12: "%02x%02x" % (exercise_byte, main)}
    if exer is not None:
        items[28] = EXER[exer]
    t, hints = decode(items)
    return t.get("identity"), hints["affil"], t.get("exercise", False)


@pytest.mark.parametrize("main", range(7))
def test_each_primary_identity(main):
    word, side = MAIN[main]
    for exer in (None, 0, 1, 2):
        assert identity(main, 0, exer) == (word, side, False)


def test_exercise_identities():
    assert identity(3, 5) == ("joker", "hostile", True) and identity(3, 6) == ("faker", "hostile", True)
    assert identity(3, 4) == ("neutral", "neutral", True) and identity(3, 1) == ("unknown", "unknown", True)
    assert identity(3, 2, 3) == ("assumed_friend", "friendly", True) and identity(3, 3, 3) == ("friend", "friendly", True)
    assert identity(5, 0, 3) == ("joker", "hostile", True) and identity(6, 0, 3) == ("faker", "hostile", True)
    assert identity(3, 0, 3) == ("pending", "unknown", True)                     # exercise, and its identity is pending
    assert identity(3, 6, 2) == ("friend", "friendly", False)                    # "no exercise": the exercise octet says nothing
    t, _ = decode({**TRACK, 12: "0603"})
    assert (t["primary_identity"], t["exercise_identity"], t["identity"]) == ("friend", "faker", "faker")


def test_nothing_makes_a_friend_of_what_the_main_identity_does_not_call_one():
    for main in (0, 1, 4, 5, 6, 9):
        for exercise_byte in range(8):
            for exer in (None, 3):
                assert identity(main, exercise_byte, exer)[1] != "friendly", (main, exercise_byte, exer)


def side_of(flag, main, octet):
    """The side and the exercise mark, from the rules: the exercise octet is heard on a friend, or when I204/170 says exercise (3);
    it never makes a friend of anyone else, and an enemy stays an enemy."""
    sides = ("unknown", "unknown", "friendly", "friendly", "neutral", "hostile", "hostile")        # main 0..6 and octet 0..6
    own = sides[main] if main < 7 else "unknown"
    if main in (5, 6):
        return own, flag == 3
    if flag != 3 and (flag == 2 or main not in (2, 3) or not 1 <= octet <= 6):
        return own, False
    played = sides[octet] if octet < 7 else "unknown"
    return (own if played == "friendly" and main not in (2, 3) else played), True


@pytest.mark.parametrize("flag", [None, 2, 3])
@pytest.mark.parametrize("main", [0, 1, 2, 3, 4, 5, 6, 9])
def test_the_side_for_every_flag_main_identity_and_exercise_octet(flag, main):
    for octet in (0, 1, 2, 3, 4, 5, 6, 9):
        assert identity(main, octet, flag)[1:] == side_of(flag, main, octet), octet


def test_a_hostile_or_suspect_main_identity_is_never_drawn_otherwise():
    for main in (5, 6):
        for octet in range(256):
            for exer in EXER:
                assert identity(main, octet, exer)[1] == "hostile", (main, octet, exer)
    t, _ = decode({**TRACK, 12: "0306"})                                        # the octet's word is kept, it just decides nothing
    assert (t["identity"], t["exercise_identity"], t["affiliation"]) == ("hostile", "friend", "hostile") and "exercise" not in t


def test_codes_outside_the_tables_decide_nothing():
    assert identity(7) == (None, "unknown", False) and identity(200, 200) == (None, "unknown", False)
    t, hints = decode({**TRACK, 7: "06", 10: "10", 12: "0909", 13: "07", 17: "0c", 18: "04", 19: "03", 20: "040101", 24: "05",
                       30: "c0" + chars("ABC"), 32: "08", 33: "030101", 35: "03"})
    assert t["affiliation"] == "unknown"
    assert not {"object_status", "track_quality", "identity", "environment", "object_type", "track_mode", "detection_kind",
                "strength_min", "strength_max", "iff4", "target_identification_source", "resource_availability", "size_min_km",
                "acknowledgement"} & set(t)
    assert (hints["domain"], hints["entity"], hints["affil"]) == ("land", "unit", "unknown")          # an unknown dimension is no aircraft
    t, _ = decode({**TRACK, 27: "f8" + "09" + "50" + "30" + "0000" + "7f", 26: "20" + "f800"})
    assert not {"platform_confidence", "platform_activity_code", "platform_type_code", "specific_type_code", "nationality_code",
                "com_capability", "flight_status", "on_ground"} & set(t)
    t, _ = decode({**SHORT, 9: "40000001" + "00000000"})
    assert "lat_deg" not in t


def test_the_other_forms_of_strength_size_and_vertical_rate():
    t, _ = decode({**TRACK, 20: "000009", 33: "000005"})
    assert t["strength_min"] == 9 and "strength_max" not in t and t["size_min_km"] == 5 and "size_max_km" not in t
    t, _ = decode({**TRACK, 20: "010009", 33: "010005"})
    assert t["strength_max"] == 9 and "strength_min" not in t and t["size_max_km"] == 5 and "size_min_km" not in t
    t, _ = decode({**TRACK, 20: "020902", 11: ((1 << 61) | (40 << 44)).to_bytes(8, "big").hex()})
    assert (t["strength_min"], t["strength_max"], t["vertical_rate_ms"]) == (2, 9, 5.0) and "mach" not in t
    t, _ = decode({**TRACK, 11: (40 << 44).to_bytes(8, "big").hex()})
    assert "vertical_rate_ms" not in t
    t, _ = decode({**TRACK, 26: "40" + "00" * 6, 30: "80" + chars("ABC")})       # an empty aircraft callsign does not hide the other one
    assert (t["callsign"], t["callsign_source"], t["target_identification_source"]) == ("ABC", "operator", "operator")


@pytest.mark.parametrize("code", [871, 1191, 1201, 1202, 1931, 2631, 10181, 10521, 10541, 10591, 10611, 10631, 11151, 11152, 11161, 11181, 11531])
def test_orders_reports_and_reference_points_are_messages(code):
    for extra in ({}, {7: "04"}):
        t, hints = decode({**TRACK, 3: "%04x" % code, **extra})
        assert hints == {"event": "message"} and "_delete" not in t and t["message_type"]


@pytest.mark.parametrize("code", [1941, 2691, 2891, 11501, 11891, 9999])
def test_track_messages_and_unlisted_codes_with_a_position_are_tracks(code):
    assert decode({**TRACK, 3: "%04x" % code})[1] == {"event": "track", "domain": "air", "affil": "friendly", "entity": "aircraft"}


@pytest.mark.parametrize("frn, item", [(5, "00060000002a"), (35, "01"), (36, "00"), (37, "08494c")])
def test_a_command_item_makes_a_message(frn, item):
    assert decode({**TRACK, frn: item, 7: "04"})[1] == {"event": "message"}


def test_points():
    for extra in ({3: "0777"}, {3: "079f"}, {17: "04"}):                        # 1911 emergency, 1951 land point, type point
        assert decode({**TRACK, **extra})[1] == {"event": "track", "domain": "air", "affil": "friendly", "entity": "unit"}
    assert decode({**SHORT, 3: "079f"})[1]["domain"] == "land"


def strobe(description):
    return "%04x" % (description << 5) + "00" * 10


def test_of_the_ew_data_only_a_stated_fix_is_drawn():
    for extra in ({3: "0781"}, {17: "01"}, {17: "03"}, *({34: strobe(d)} for d in range(1, 8))):
        assert decode({**TRACK, **extra})[1] == {"event": "message"}, extra
    assert decode({**TRACK, 17: "02", 34: strobe(3)})[1] == {"event": "message"}
    for extra in ({17: "02"}, {34: strobe(0)}, {3: "0781", 34: strobe(0)}):
        assert decode({**TRACK, **extra})[1] == {"event": "track", "domain": "air", "affil": "friendly", "entity": "unit"}, extra


def test_deletes_and_lost_objects():
    t, hints = decode({1: "0709", 4: NTN, 7: "04"})
    assert t["_delete"] is True and t["track_num"] == NTN_INT and t["uid"] == "LINK16-TN-135763"
    assert hints == {"event": "track", "domain": "air", "affil": "unknown", "entity": "aircraft"}
    bearing = {1: "0709", 4: NTN, 7: "04", 34: strobe(3)}                       # the number may be the sensor's
    assert decode(bearing)[1] == {"event": "message"} and "_delete" not in decode(bearing)[0]
    t, hints = decode({**TRACK, 7: "04"})
    assert t["_delete"] is True and hints["event"] == "track"
    t, hints = decode({1: "0709", 4: NTN, 7: "05"})                              # lost is not deleted
    assert "_delete" not in t and t["object_status"] == "lost" and hints == {"event": "message"}
    assert decode({**TRACK, 7: "05"})[1]["event"] == "track"
    assert decode({1: "0709", 4: NTN, 12: "0006"})[1] == {"event": "message"}    # no position, no delete


def _match(pattern, topic):
    regex = pattern.replace("**", "\0").replace("*", "[^/]+").replace("\0", ".*")
    return re.match("^" + regex + "$", topic + "/x") is not None


ENVIRONMENTS = {None: "air", 0: "air", 1: "space", 2: "air", 3: "sea", 4: "sea", 5: "land", 6: "land"}


def test_every_combination_is_drawn_by_both_c2s_on_the_right_side():
    from layers.vendors.sitaware import sitaware_layer
    from layers.vendors.tak import tak_layer
    seen = set()
    for env, domain in ENVIRONMENTS.items():
        for main in (None, *range(7)):
            for kind in (None, 13, 19, 44, 22):
                for extra in ({}, {17: "04"}):
                    items = {**SHORT, **extra}
                    if env is not None:
                        items[13] = "%02x" % env
                    if main is not None:
                        items[12] = "00%02x" % main
                    if kind is not None:
                        items[27] = "20" + "%02x" % kind
                    track, hints = decode(items)
                    assert hints["domain"] == ("land" if extra and env in (None, 0) else domain)       # a point is not assumed to fly
                    topic = "{domain}/007-009/rap/{affil}/{entity}".format(**hints)
                    cot = [v for p, (v, _s) in tak_layer._TOPIC_COT.items() if _match(p, topic)]
                    sidc = [v for p, v in sitaware_layer._TOPIC_SIDC.items() if _match(p, topic)]
                    assert cot and sidc, topic
                    for value, want, at in ((cot[0], hints["affil"][0], 2), (sidc[0], hints["affil"][0].upper(), 1)):
                        drawn = value(dict(track)) if callable(value) else value
                        assert drawn[at] == want, (topic, drawn)
                    seen.add((hints["domain"], hints["entity"]))
    assert seen == {("air", "aircraft"), ("air", "uav"), ("air", "missile"), ("air", "unit"), ("space", "satellite"), ("space", "unit"),
                    ("sea", "vessel"), ("sea", "unit"), ("land", "unit")}


def test_platform_types_count_only_for_the_air_and_missiles_only_when_hostile():
    kind = lambda code, env="02", main="0006": decode({**TRACK, 12: main, 13: env, 27: "20" + "%02x" % code})[1]["entity"]
    assert kind(19) == kind(20) == "uav" and kind(13) == kind(37) == kind(45) == "missile"
    assert kind(12) == kind(36) == kind(46) == "aircraft"
    assert kind(13, main="0003") == "unit" and kind(19, env="05") == "unit" and kind(13, env="00") == "aircraft"
    assert decode({**TRACK, 13: "04"})[1]["entity"] == "unit" and decode({**TRACK, 13: "04"})[0]["environment"] == "subsurface"


@pytest.mark.parametrize("cut", range(1, len(bytes.fromhex(record(FULL)))))
def test_a_cut_record_is_refused(cut):
    with pytest.raises(ValueError):
        cat204.decode_record(bytes.fromhex(record(FULL))[:cut], 0)


def test_set_spare_bits_are_ignored():
    assert decode({**SHORT, 15: "0104", 27: "04"})[0]["lat_deg"] == 45.0


def test_through_the_category_decoder_a_delete_finds_the_track():
    from protocols.vendors.asterix.cat import new_decoder

    def block(items):
        body = bytes.fromhex(record(items))
        return bytes([204]) + (len(body) + 3).to_bytes(2, "big") + body

    for extra, found in (({}, [("LINK16-TN-135763", 45.0, True)]), ({26: "80" + "4a1b2c"}, [])):     # an ICAO address: left to go stale
        decoder = new_decoder({"category": "204"})
        assert len(decoder.decode(block({**TRACK, **extra}), "x")) == 1
        deleted = decoder.decode(block({1: "0709", 4: NTN, 7: "04"}), "x")
        assert [(r.get("uid"), r.get("lat_deg"), r.get("_delete")) for r, _ in deleted] == found


@pytest.mark.parametrize("bad", ["0101010101" + "10", record({**SHORT, 25: "ff00"})])
def test_impossible_records_are_refused(bad):
    with pytest.raises(ValueError):
        cat204.decode_record(bytes.fromhex(bad), 0)
