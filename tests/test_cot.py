"""protocols/vendors/tak/cot.py: a CoT event becomes a normalized track; only atoms with a real position; no DTDs; our own export is not read back."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "compose"))
from protocols.vendors.tak import cot  # noqa: E402

EVENT = ('<event version="2.0" uid="{uid}" type="{type}" how="m-g" time="2026-11-11T10:00:00Z" start="2026-11-11T10:00:00Z" '
         'stale="2026-11-11T10:05:00Z"><point lat="{lat}" lon="{lon}" hae="12" ce="5" le="5"/>{detail}</event>')


def ev(uid="PL-1", type="a-h-A-M-F", lat="52.1", lon="21.0", detail="<detail/>"):
    return EVENT.format(uid=uid, type=type, lat=lat, lon=lon, detail=detail).encode()


def test_an_atom_becomes_a_track_with_domain_affiliation_and_entity():
    [(record, hints)] = cot.decode(ev(), "peer-pl:cot")
    assert record["uid"] == "PL-1" and record["lat_deg"] == 52.1 and record["lon_deg"] == 21.0 and record["alt_m"] == 12.0
    assert record["_src"] == "peer-pl:cot" and record["_ingress"] == "cot"
    assert hints == {"domain": "air", "affiliation": "hostile", "entity": "aircraft"}


def test_speed_course_and_callsign_are_carried():
    [(record, _)] = cot.decode(ev(detail='<detail><track course="90" speed="12.5"/><contact callsign="Alpha"/></detail>'))
    assert record["heading_deg"] == 90.0 and record["speed_ms"] == 12.5 and record["callsign"] == "Alpha"


def test_only_atoms_with_a_real_position_are_tracks():
    assert cot.decode(ev(type="t-x-d-d")) == [] and cot.decode(ev(type="b-t-f")) == []
    assert cot.decode(ev(lat="0", lon="0")) == []                                 # TAK's "no position"
    assert cot.decode(b"not xml") == [] and cot.decode(b"") == []


def test_a_doctype_is_refused_not_resolved():
    bomb = b'<?xml version="1.0"?><!DOCTYPE e [<!ENTITY x "boom">]>' + ev()
    assert cot.decode(bomb) == []


def test_our_own_exported_frame_is_not_read_back():
    assert cot.decode(ev(detail='<detail><efdi role="fabric-export"/></detail>')) == []


def test_sniff_recognises_a_cot_event_only():
    assert cot.sniff(ev()) == ev() and cot.sniff(b'<?xml version="1.0"?>' + ev()) is not None
    assert cot.sniff(b'<nvg xmlns="x"/>') is None and cot.sniff(b'{"a": 1}') is None


def test_the_route_reads_cot_from_a_peer_and_names_the_key_by_domain():
    import json
    route = json.loads((pathlib.Path(cot.__file__).with_name("cot.route.json")).read_text())
    assert route["protocol"] == "protocols.vendors.tak.cot" and "{domain}/cot/{affiliation}/{entity}" in route["output"]
