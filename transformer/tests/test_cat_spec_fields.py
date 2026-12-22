"""Field sizes, bits and record handling of the radar decoder, against the EUROCONTROL layouts (the .ast files named in protocols/vendors/asterix/cat.py).
The frames are hand-built: each one failed before 2026-12-22."""

import json
import math
from pathlib import Path

import pytest

from protocols.vendors.asterix import cat
from protocols.vendors.random import radar_privacy
from layers.vendors.tak import tak_layer
from translator import checks, engine

FILE = json.loads((Path(cat.__file__).parent / "cat.route.json").read_text())


def route(number):
    entry = next(r for r in FILE["routes"] if r["vars"]["N"] == str(number))
    merged = {**FILE["defaults"], **entry}
    return json.loads(json.dumps(merged).replace("<N>", str(number)))


def decode(number, *frames, **options):
    decoder = cat.new_decoder(dict(options, category=str(number)))
    return [record for frame in frames for record, _ in decoder.decode(bytes.fromhex(frame), "x")]


def published(number, *frames, **options):
    r = route(number)
    decoder = cat.new_decoder(dict(options, category=str(number)))
    transforms = checks.make_transforms(r.get("transforms", []), "root", None)
    return [item for frame in frames for item in engine.process(r, "k", bytes.fromhex(frame), "root", {}, protocol=decoder, specs=True, transforms=transforms)]


@pytest.fixture(autouse=True)
def private_state(tmp_path, monkeypatch):
    monkeypatch.setenv("POD_STATE_DIR", str(tmp_path))
    radar_privacy._cache.clear()
    yield
    radar_privacy._cache.clear()


# ---- records of one block

def test_every_plot_of_a_cat001_block_is_read():
    one = cat.encode_cat001_record({"sac": 1, "sic": 2, "range_nm": 10.0, "azimuth_deg": 90.0})
    two = cat.encode_cat001_record({"sac": 1, "sic": 2, "range_nm": 20.0, "azimuth_deg": 180.0})
    block = cat._data_block(1, one + two).hex()
    assert [round(r["rho_nm"]) for r in decode(1, block, site_lat="54.5", site_lon="25.0")] == [10, 20]


def test_a_north_marker_after_a_sector_crossing_is_read():
    out = decode(34, "220011e007090201f400e007090101f400", site_lat="54.5", site_lon="25.0")
    assert [r["msg_type"] for r in out] == ["north_marker"]


def test_a_broken_record_does_not_take_the_good_ones_before_it():
    good = cat.encode_cat062_record({"sac": 7, "sic": 9, "lat_deg": 54.0, "lon_deg": 25.0, "track_num": 5, "_ts": 1.0}, 7, 9)
    assert [r["track_num"] for r in decode(62, cat._data_block(62, good + b"\xff\xff").hex())][:1] == [5]
    assert decode(4, "0400149fa6955138b6922b238efafb2b96126e79") is not None
    assert decode(7, "070020dd530ec37fa8097d8fc533d1da50d6b3a96478dc0d8d71856b95197290") is not None


# ---- CAT-062

def test_cat062_meteo_is_eight_octets_whatever_is_valid():
    out = decode(62, "3e00309918070901f400009b05b000471c71010104800032000000000000059908070901f400009b4e8100471c710006")
    assert [r["track_num"] for r in out] == [5, 6]
    assert out[0]["wind_speed_kt"] == 50 and "temp_c" not in out[0]


def test_cat062_last_measured_mode_c_is_two_octets():
    out = decode(62, "3e002c99090102070901f400009b05b000471c71000590070900289908070901f400009b4e81004765430006")
    assert [r["track_num"] for r in out] == [5, 6]


def test_cat062_track_number_has_sixteen_bits():
    assert decode(62, "3e00149908070901f400009b05b000471c711064")[0]["track_num"] == 4196


def test_cat062_mode4_friendly_is_no_emergency_and_ems_is_read():
    track = decode(62, "3e0019990c070901f400009b05b000471c7100050101210128")[0]
    assert track["is_military"] is True and "mil_emergency" not in track
    assert (track["emergency_code"], track["emergency_str"]) == (5, "UNLAWFUL INTERFERENCE")


def test_cat062_an_unvalidated_measured_code_does_not_replace_the_tracks_code():
    track = decode(62, "3e001d99490102070901f400009b05b000471c71029c00058807098fc0")[0]
    assert (track["squawk"], track["meas_squawk"], track["meas_squawk_valid"]) == ("1234", "7700", False)


def test_cat062_hides_the_measuring_radars_range_and_azimuth():
    (topic, record, spec), = published(62, "3e001d99090102070901f400009b05b000471c710007c0070932004000")
    assert "meas_range_nm" not in record and "meas_az_deg" not in record and record["lat_deg"]
    assert spec["_frame"] is None                       # the raw frame holds them too


# ---- end of track, identity

def test_an_end_of_track_without_a_position_removes_the_marker_it_belongs_to():
    first, end = decode(62, "3e00149908070901f400009b05b000471c710005", "3e000e910c070901f40000050140")
    assert end["_delete"] is True and (end["lat_deg"], end["track_num"]) == (first["lat_deg"], 5)


def test_an_end_of_track_nobody_saw_or_of_an_aircraft_with_an_address_is_not_sent():
    assert decode(62, "3e000e910c070901f40000050140") == []
    decoder = cat.new_decoder({"category": "62"})
    assert decoder._remember({"sac": 7, "sic": 9, "lat_deg": 54.0, "lon_deg": 25.0, "track_num": 5, "icao24": "4ca123"})
    assert not decoder._remember({"sac": 7, "sic": 9, "track_num": 5, "_delete": True})    # other sensors may still feed the marker of that address


def test_cat048_end_of_track_is_a_delete():
    assert decode(48, "300013b91207095180320040004fc000210180")[0]["_delete"] is True


def test_cat001_track_status_bits():
    # FSPEC: 010, 020, 161 and, in octet 2, 170; descriptor 0x80 = track; status octet 1 with GHO and FX, octet 2 with TRE
    message = cat._cat1_decode_cat001(bytes.fromhex("e1040102800007" + "0380"))
    assert (message["track_num"], message["ghost_track"], message["_delete"]) == (7, True, True)


def test_plots_without_a_track_number_are_not_one_marker():
    a, b = decode(48, "30000bb007092032000000", "30000bb007092032008000", site_lat="54.5", site_lon="25.0")
    assert "radar_id" not in a and tak_layer._uid(a) != tak_layer._uid(b) and a["stale_s"] < 60


# ---- CAT-048 heights

def test_slant_range_becomes_ground_range():
    plot, = decode(48, "30000c9407090a0000000578", site_lat="54.5", site_lon="25.0")
    ground_m = (plot["lat_deg"] - 54.5) * 111_195
    assert abs(ground_m - math.sqrt(18520 ** 2 - 10668 ** 2)) < 40


def test_cat048_encoder_is_the_inverse():
    track = {"sac": 1, "sic": 2, "lat_deg": 54.7, "lon_deg": 25.2, "alt_baro_ft": 35000, "track_num": 3, "_ts": 1.0}
    frame = cat.encode_cat048([track], 1, 2, (54.5, 25.0)).hex()
    out, = decode(48, frame, site_lat="54.5", site_lon="25.0")
    assert abs(out["lat_deg"] - 54.7) < 0.001 and abs(out["lon_deg"] - 25.2) < 0.001


def test_3d_height_is_fourteen_bits():
    assert decode(48, "30000e91010807090a0000003fff", site_lat="54.5", site_lon="25.0")[0]["alt_3d_ft"] == -25


def test_a_garbled_height_or_code_is_kept_apart():
    plot, = decode(48, "30000c9407090a000000c578", site_lat="54.5", site_lon="25.0")
    assert "alt_baro_ft" not in plot and plot["alt_baro_ft_raw"] == 35000
    record = {"squawk": "7700", "squawk_garbled": True}
    cat._keep_valid(record)
    assert record["squawk_raw"] == "7700" and "squawk" not in record


# ---- CAT-021

def test_a_fractional_climb_rate_is_drawn():
    track, = decode(21, "15001485110120070926c16c11c71c4ca1230040")
    assert "ft/min" in tak_layer.track_to_cot(track, "a-n-A-C-F")


def test_adsb_priority_status_reaches_the_card():
    track, = decode(21, "15001385110140070926c16c11c71c4ca12314")
    assert track["emergency_str"] == "UNLAWFUL INTERFERENCE" and "UNLAWFUL INTERFERENCE" in tak_layer.track_to_cot(track, "a-n-A-C-F")


def test_an_adsb_drone_is_drawn_as_a_drone():
    from layers.vendors.sitaware import sitaware_layer
    track, = decode(21, "1500148511010140070926c16c11c71c4ca1230d")
    assert track["emitter_category_str"] == "UAV"
    assert tak_layer._wing("a-n-A-C-F")(track) == "a-n-A-M-F-Q" and sitaware_layer._civil_air_sidc(track) == "SNAPMFQ---*****"


def test_a_radar_clock_ahead_of_ours_is_not_a_day_old(monkeypatch):
    from datetime import datetime, timezone
    now = datetime.now(tz=timezone.utc)
    ahead = (now.hour * 3600 + now.minute * 60 + now.second + 5) % 86400
    assert tak_layer._track_age({"tod_s": ahead}) == "(0s ago)"


def test_a_reused_radar_number_gets_its_own_marker():
    first = {"radar_id": "CAT48-001-002-0003", "uid": "1-2-3", "track_generation": 0}
    assert tak_layer._uid(first) != tak_layer._uid(dict(first, uid="1-2-3-g1", track_generation=1))


def test_an_anonymous_address_names_no_aircraft():
    track, = decode(21, "150013e510070960000526c16c11c71c4ca123")
    assert "icao24" not in track and track["icao24_raw"] == "4ca123"


# ---- where a sensor stands stays on this host

@pytest.mark.parametrize("number, frame", [
    (16, "10000e82070926c16c1611c71c71"), (19, "13000f818007091360b60b08e38e38"), (25, "19000f810807094d82d82d238e38e3"),
])
def test_a_sensors_own_position_is_not_published(number, frame):
    (topic, record, spec), = published(number, frame)
    assert not {"lat_deg", "lon_deg", "site_lat", "site_lon", "site_alt_m"} & set(record) and spec["json_only"] is True


def test_a_hidden_radars_height_is_not_published():
    (_, record, _), = published(34, "220015e91007090101f4000200009626c16c11c71c")
    assert "site_alt_m" not in record and "lat_deg" not in record


@pytest.mark.parametrize("code,feet", [(0x248, 5000), (0x362, 10000), (0x661, 35000)])
@pytest.mark.parametrize("fspec,read", [("8110", lambda d: cat._cat20_decode_cat020_record(d, 0)), ("810110", lambda d: cat._cat48_decode_cat048_record(d, 0, None, None))],
                         ids=["cat20", "cat48"])
def test_mode_c_height_skips_the_two_spare_bits(fspec, read, code, feet):
    """I020/100 and I048/100 are the same item: V, G, two spare bits, then the twelve pulses."""
    record, end = read(bytes.fromhex(fspec + "0102" + "%04x" % code + "0000"))
    assert record["mode_c_alt_ft"] == feet and end == len(fspec) // 2 + 6


def test_a_block_of_another_edition_is_not_read_as_targets():
    """An older CAT-062 has other items behind the same field numbers. Read with this layout, its time of day is past midnight and its positions are
    nonsense that can still fall on the map. Seen in recorded traffic that no decoder at hand could read."""
    from protocols.vendors.asterix import cat

    def block(time_of_day: float) -> bytes:
        body = bytes([0b10111000, 25, 100, 1]) + int(time_of_day * 128).to_bytes(3, "big") + int(54.0 / (180 / 2 ** 25)).to_bytes(4, "big") + int(25.0 / (180 / 2 ** 25)).to_bytes(4, "big")
        return bytes([62]) + (len(body) + 3).to_bytes(2, "big") + body

    decoder = cat.new_decoder({"category": "62"})
    assert len(decoder.decode(block(46000.0), "x")) == 1
    assert decoder.decode(block(122880.0), "x") == []


# --- Mode 1 and Mode 5 height ---

def test_mode_1_is_three_bits_and_two_bits():
    """A4 A2 A1 B2 B1 (the order I048/065 gives): the first digit goes to 7, the second to 3. Read as one octal number 73 became 37."""
    from protocols.vendors.asterix.common import mode1_text
    assert [mode1_text(bits) for bits in (0b11111, 0b10001, 0b00110, 0)] == ["73", "41", "12", "00"]


def test_every_category_with_mode_1_reads_it_so():
    source = Path(cat.__file__).read_text(encoding="utf-8")
    assert source.count("mode1_text(b & 0x1F)") == 3 and "{:02o}" not in source          # CAT-007, 020, 048


def test_the_mode_5_height_is_in_25_feet_whatever_its_resolution():
    """I062/110 GA: the resolution bit says how the height was measured, not the unit of the number."""
    for resolution in (0x00, 0x40):
        out, end = cat._cat7__decode_085(bytes([0x10, resolution | 0x01, 0x90]), 0)      # 400 x 25 ft
        assert out["mode5_gnss_alt_ft"] == 10000 and end == 3


def test_the_extended_mode_1_code_of_cat_062_keeps_its_four_digits():
    # FRN 24 is I062/110; one subfield, #5: spare(4) and twelve bits. A position (FRN 5) so that the track counts.
    record = bytes.fromhex("89010120") + bytes([1, 2]) + (1 << 24).to_bytes(4, "big") + (1 << 23).to_bytes(4, "big") + bytes([0x08, 0x0E, 0xCA])
    [(track, _)] = cat.new_decoder({"category": "62"}).decode(bytes([62]) + (len(record) + 3).to_bytes(2, "big") + record, "x")
    assert track["mode1"] == "7312"


def test_mode_1_gets_no_invented_meaning():
    remarks = tak_layer.track_to_cot({"uid": "A", "lat_deg": 54, "lon_deg": 25, "mode1": "31", "_ts": 1.0}, "a-u-A")
    assert "MODE 1 (NATO MIL ID): 31" in remarks and "AWACS" not in remarks


def test_the_mode_1_confidence_bits_of_cat_007():
    """I007/065 (FRN 28): three spare bits, then A4 A2 A1 B2 B1."""
    record = cat._cat7_decode_cat007(bytes.fromhex("01010102" + "12"))
    assert [name for name, low in record["mode1_confidence"].items() if low] == ["qa4", "qb2"]
