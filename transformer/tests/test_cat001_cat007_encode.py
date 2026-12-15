"""CAT-001 and CAT-007 encoders (polar): what we encode, our own decoders read back."""

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/protocols"):
    sys.path.insert(0, os.fspath(ROOT / sub))

from protocols.vendors.asterix import cat  # noqa: E402

SITE = (54.6, 25.2)
PLOT = {"range_nm": 40.5, "azimuth_deg": 123.45, "squawk": "2000", "alt_baro_ft": 36000.0, "sac": 7, "sic": 9, "ssr_psr": "combined", "antenna": 2}


def test_cat001_plot_and_track_roundtrip():
    out = cat._cat1_decode_cat001(cat.encode_cat001_record(PLOT)[0:], None, None)
    assert (out["sac"], out["sic"], out["is_track"], out["antenna"]) == (7, 9, False, 2)
    assert abs(out["rho_nm"] - 40.5) < 1 / 128 and abs(out["theta_deg"] - 123.45) < 0.006 and out["mode3a_squawk"] == "2000" and out["alt_baro_ft"] == 36000
    track = {**PLOT, "is_track": True, "track_num": 4321, "speed_ms": 230.0, "heading_deg": 271.5, "confirmed": False, "radar_type": "ssr_combined"}
    out = cat._cat1_decode_cat001(cat.encode_cat001_record(track), None, None)
    assert out["is_track"] is True and out["track_num"] == 4321 and out["confirmed"] is False and out["radar_type"] == "ssr_combined"
    assert abs(out["speed_ms"] - 230.0) < 0.2 and abs(out["heading_deg"] - 271.5) < 0.01 and out["mode3a_squawk"] == "2000"


def test_cat001_position_with_a_site_and_refusals():
    record = cat.encode_cat001_record({"lat_deg": 54.9, "lon_deg": 25.9, "sac": 1, "sic": 2}, site=SITE)
    out = cat._cat1_decode_cat001(record, SITE[0], SITE[1])
    assert abs(out["lat_deg"] - 54.9) < 0.003 and abs(out["lon_deg"] - 25.9) < 0.003
    assert cat.encode_cat001_record({"lat_deg": 54.9, "lon_deg": 25.9}) is None and cat.encode_cat001_record({**PLOT, "range_nm": 600}) is None
    block = cat.encode_cat001([PLOT, {}])
    assert block[0] == 1 and int.from_bytes(block[1:3], "big") == len(block)


def test_cat007_downlink_roundtrip():
    track = {**PLOT, "icao24": "4ca7b1", "callsign": "RYR123", "track_num": 77, "tod_s": 100.25}
    out = cat._cat7_decode_cat007(cat.encode_cat007_record(track))
    assert (out["sac"], out["sic"], out["icao24"], out["callsign"], out["track_num"], out["mode3a_squawk"], out["msg_type"]) == (7, 9, "4ca7b1", "RYR123", 77, "2000", "target_report")
    assert abs(out["rho_nm"] - 40.5) < 1 / 256 and abs(out["theta_deg"] - 123.45) < 0.006 and abs(out["flight_level"] - 360.0) < 0.01 and out["is_uplink"] is False
    assert cat.encode_cat007_record({**track, "range_nm": 300}) is None and cat.encode_cat007_record({"lat_deg": 1, "lon_deg": 1}) is None
    block = cat.encode_cat007([track, {}])
    assert block[0] == 7 and int.from_bytes(block[1:3], "big") == len(block)
