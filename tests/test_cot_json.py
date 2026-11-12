"""protocols/vendors/tak/cot_json.py: a "tak_cot" JSON envelope gives the same track as its CoT XML; anything else is dropped."""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "compose"))
from protocols.vendors.tak import cot, cot_json  # noqa: E402

XML = ('<event version="2.0" uid="SIM-PL-ASTX-0-1-TN-3" type="a-u-A-M-F-Q" how="m-s" time="2026-11-12T13:44:27.828Z" '
       'start="2026-11-12T13:44:27.828Z" stale="2026-11-12T13:44:57.828Z"><point lat="53.248483" lon="24.088214" hae="4267.2" '
       'ce="9999999.0" le="9999999.0" /><detail><archive /><contact callsign="SIM-TN3-3522" /><track course="95.9" speed="200.0" />'
       '<remarks>SYNTHETIC - simulated track, not a real detection</remarks></detail></event>')


def env(xml=XML, **extra):
    return json.dumps({"kind": "tak_cot", "site_id": "partner-converter", "sequence": 40091, "timestamp": "2026-11-12T13:44:27.830Z",
                       "cot_uid": "SIM-PL-ASTX-0-1-TN-3", "cot_type": "a-u-A-M-F-Q", "cot_xml": xml, **extra}).encode()


def test_envelope_gives_the_track_of_its_xml_and_keeps_the_synthetic_flag():
    [(a, ha)] = cot_json.decode(env(synthetic=True), "peer-pl:x")
    [(b, hb)] = cot.decode(XML.encode(), "peer-pl:x")
    for key in ("uid", "lat_deg", "lon_deg", "alt_m", "heading_deg", "speed_ms", "callsign", "cot_type"):
        assert a[key] == b[key], key
    assert ha == hb and a["_ingress"] == "cot-json" and a["simulated"] is True and "simulated" not in b


def test_not_flagged_synthetic_is_not_marked_simulated():
    [(a, _)] = cot_json.decode(env())
    assert "simulated" not in a


def test_other_input_is_dropped():
    assert cot_json.decode(b"not json") == [] and cot_json.decode(b"[1]") == []
    assert cot_json.decode(json.dumps({"kind": "other", "cot_xml": XML}).encode()) == []
    assert cot_json.decode(json.dumps({"kind": "tak_cot"}).encode()) == []
    assert cot_json.decode(env(xml="<event")) == []                                           # broken XML
    assert cot_json.decode(env(xml=XML.replace("a-u-A-M-F-Q", "t-x-d-d"))) == []              # not an atom
    assert cot_json.decode(env(xml='<!DOCTYPE x [<!ENTITY a "b">]>' + XML)) == []              # DTD refused


def test_sniff_only_claims_the_envelope():
    assert cot_json.sniff(env()) is not None
    assert cot_json.sniff(json.dumps({"tracks": []}).encode()) is None and cot_json.sniff(XML.encode()) is None
