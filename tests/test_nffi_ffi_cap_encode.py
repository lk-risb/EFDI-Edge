"""NFFI, FFI and CAP builders: what we write, the existing parsers read back."""

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/protocols"):
    sys.path.insert(0, os.fspath(ROOT / sub))

from protocols.vendors.nffi import ffi, nffi  # noqa: E402
from protocols.vendors.random import cap  # noqa: E402

TRACK = {"lat_deg": 54.687157, "lon_deg": 25.279652, "geo_alt_m": 123.4, "heading_deg": 271.5, "speed_ms": 12.5, "unit_type": "SFGPUCI----A---",
         "callsign": "ALPHA-1", "source_system": "EFDI-LTU", "source_subsystem": "TAK", "transponder_id": "ANDROID-abc", "emergency": True, "nffi_strength": 4,
         "nffi_status": "OPERATIONAL", "nffi_date_time": "20261103171500", "classification": "NATO RESTRICTED", "nffi_sec_policy": "0", "nffi_sec_category": "0"}


def test_nffi_roundtrip_both_versions():
    for version in ("1.3", "1.4"):
        [out] = nffi.parse_nffi(nffi.build_nffi([TRACK], version=version, country="LTU"))
        assert out["uid"] == "NFFI-EFDI-LTU-TAK-ANDROID-abc" and out["callsign"] == "ALPHA-1" and out["unit_type"] == "SFGPUCI----A---"
        assert abs(out["lat_deg"] - 54.687157) < 1e-6 and abs(out["lon_deg"] - 25.279652) < 1e-6 and out["geo_alt_m"] == 123.4
        assert out["heading_deg"] == 271.5 and abs(out["speed_ms"] - 12.5) < 0.01 and out["emergency"] is True and out["nffi_strength"] == 4
        assert out["nffi_status"] == "OPERATIONAL" and out["nffi_date_time"] == "20261103171500" and out["classification"] == "NATO RESTRICTED"
        assert out["nffi_echelon"] == "Team/Crew"


def test_nffi_several_tracks_and_refusals():
    out = nffi.parse_nffi(nffi.build_nffi([TRACK, {"lat_deg": 95.0, "lon_deg": 0}, {"lat_deg": -33.5, "lon_deg": -70.25, "callsign": "B"}]))
    assert [round(t["lat_deg"], 2) for t in out] == [54.69, -33.5]
    assert nffi.build_nffi([{"lat_deg": 95.0, "lon_deg": 0}]) is None and nffi.build_nffi([TRACK], version="9.9") is None


def test_ffi_roundtrip_including_the_southern_western_hemisphere():
    tracks = ffi.parse_ffi(ffi.build_ffi([{**TRACK, "symbol_standard": "APP-6(B)", "ffi_time_epoch_s": 1793718900.0},
                                          {"lat_deg": -33.85, "lon_deg": -70.25, "callsign": "B", "unit_type": "10031000001211000000"}], originator="LTU"))
    assert len(tracks) == 2
    first, second = tracks
    assert first["uid"] == "FFI-EFDI-LTU-TAK-ANDROID-abc" and first["callsign"] == "ALPHA-1" and first["unit_type"] == "SFGPUCI----A---" and first["symbol_standard"] == "APP-6(B)"
    assert abs(first["lat_deg"] - 54.687157) < 2e-5 and abs(first["lon_deg"] - 25.279652) < 2e-5 and first["ffi_time_epoch_s"] == 1793718900.0
    assert first["classification"] == "NATO RESTRICTED"
    assert abs(second["lat_deg"] + 33.85) < 2e-5 and abs(second["lon_deg"] + 70.25) < 2e-5
    assert ffi.build_ffi([{"lat_deg": 95.0, "lon_deg": 0}]) is None


def test_cap_roundtrip_point_polygon_circle_and_bundle():
    ring = [[25.0, 54.0], [26.0, 54.0], [26.0, 55.0], [25.0, 55.0], [25.0, 54.0]]
    base = {"cap_identifier": "A1", "cap_status": "actual", "cap_event": "Air alert", "cap_severity": "severe", "cap_urgency": "immediate", "cap_certainty": "likely",
            "cap_headline": "Head", "cap_description": "Desc", "cap_sent": 1793718000.0, "cap_effective": 1793718000.0, "cap_expires": 1793800000.0}
    records = [{**base, "lat_deg": 54.5, "lon_deg": 25.5, "geometry": {"type": "Polygon", "coordinates": [ring]}},
               {**base, "lat_deg": 54.0, "lon_deg": 25.0, "geometry": {"type": "Circle", "center": [25.0, 54.0], "radius_km": 12.5}},
               {**base, "cap_identifier": "A2", "lat_deg": 50.5, "lon_deg": 20.25}]
    documents = cap.build_cap(records)
    assert len(documents) == 2                                              # one document per alert identifier
    out = [r for doc in documents for r in cap.parse_cap(doc, now=1793719000.0)]
    assert len(out) == 3
    polygon, circle, point = out
    assert polygon["cap_identifier"] == "A1" and polygon["cap_event"] == "Air alert" and polygon["cap_severity"] == "severe" and polygon["geometry"]["type"] == "Polygon"
    assert polygon["geometry"]["coordinates"][0][0] == [25.0, 54.0] and polygon["cap_headline"] == "Head" and polygon["cap_expires"] == 1793800000.0
    assert circle["geometry"]["type"] == "Circle" and circle["radius_km"] == 12.5
    assert point["cap_identifier"] == "A2" and abs(point["lat_deg"] - 50.5) < 1e-5 and abs(point["lon_deg"] - 20.25) < 1e-5
    assert cap.build_cap([{"cap_identifier": "x"}]) == []
