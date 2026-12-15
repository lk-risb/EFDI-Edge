"""CAT-048 and CAT-034 encoders: what we encode, our own decoders read back; no radar position is ever written."""

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/protocols"):
    sys.path.insert(0, os.fspath(ROOT / sub))

from protocols.vendors.asterix.cat import (  # noqa: E402
    _cat34_decode_cat034, _cat48_decode_cat048_record, encode_cat034, encode_cat048, encode_cat048_record)

SITE = (54.6, 25.2)
TRACK = {"range_nm": 40.5, "azimuth_deg": 123.45, "tod_s": 50000.25, "icao24": "4ca7b1", "callsign": "RYR123", "squawk": "2000", "track_num": 77,
         "alt_baro_ft": 36000.0, "speed_ms": 230.0, "heading_deg": 271.5, "sac": 7, "sic": 9, "detection_type": "ssr_psr"}


def roundtrip(track, **kw):
    record = encode_cat048_record(track, **kw)
    out, pos = _cat48_decode_cat048_record(record, 0, None, None)
    assert pos == len(record), "the decoder must consume the whole record"
    return out


def test_roundtrip_of_the_polar_report():
    out = roundtrip(TRACK)
    assert (out["sac"], out["sic"], out["track_num"], out["icao24"], out["callsign"], out["squawk"], out["detection_type"]) == (7, 9, 77, "4ca7b1", "RYR123", "2000", "ssr_psr")
    assert abs(out["range_nm"] - 40.5) < 1 / 256 and abs(out["azimuth_deg"] - 123.45) < 360 / 65536 + 0.001
    assert out["alt_baro_ft"] == 36000 and abs(out["speed_ms"] - 230.0) < 0.2 and abs(out["heading_deg"] - 271.5) < 0.01


def test_a_position_with_a_site_becomes_polar_and_decodes_back_to_the_same_place():
    track = {"lat_deg": 54.9, "lon_deg": 25.9, "tod_s": 10.0, "track_num": 5}
    record = encode_cat048_record(track, sac=1, sic=2, site=SITE)
    out, _ = _cat48_decode_cat048_record(record, 0, SITE[0], SITE[1])
    assert abs(out["lat_deg"] - 54.9) < 0.002 and abs(out["lon_deg"] - 25.9) < 0.002          # 1/256 NM and 0.0055 deg of azimuth
    assert encode_cat048_record(track, sac=1, sic=2) is None                                   # no polar values and no site: nothing is guessed


def test_bad_tracks_are_refused_and_the_block_header_is_right():
    for bad in ({}, {**TRACK, "range_nm": 300}, {**TRACK, "track_num": 5000}, {**TRACK, "sac": 999}, {**TRACK, "range_nm": float("nan")}):
        assert encode_cat048_record(bad) is None
    block = encode_cat048([TRACK, {}])
    assert block[0] == 48 and int.from_bytes(block[1:3], "big") == len(block)


def test_cat034_service_message_roundtrip_and_no_site_position():
    record = encode_cat034({"msg_type": "sector_crossing", "tod_s": 100.5, "sector_deg": 90.0, "rotation_s": 4.0}, sac=7, sic=9)
    out = _cat34_decode_cat034(record)
    assert (out["sac"], out["sic"], out["msg_type"]) == (7, 9, "sector_crossing")
    assert abs(out["tod_s"] - 100.5) < 1 / 128 and abs(out["sector_deg"] - 90.0) < 1.5 and abs(out["rotation_s"] - 4.0) < 0.01
    assert "lat_deg" not in out and "site_lat" not in out and "range_m" not in out
    assert encode_cat034({"msg_type": "nonsense"}) is None and encode_cat034({"msg_type": 1, "sac": 999}) is None
