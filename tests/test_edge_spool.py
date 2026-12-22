"""Disk spool for a cut link: caps (bytes, age), paging, ack, restart survival, wire format."""

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("compose", "compose/control", "compose/bridges"):
    sys.path.insert(0, str(ROOT / sub))

from edge_spool import Spool  # noqa: E402
from protocols.vendors.random.spool_wire import pack_page, unpack_page  # noqa: E402


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def make(tmp_path, mb=1, hours=72, clock=None):
    return Spool(str(tmp_path / "s" / "spool.db"), mb * 1024 * 1024, hours * 3600, clock or Clock())


def test_wire_round_trip_and_rejects_damage():
    rows = [(1, 1.5, b"abc"), (2, 2.5, b"")]
    assert unpack_page(pack_page(rows)) == rows
    good = pack_page(rows)
    for bad in (b"", b"XXXX" + good[4:], good[:-1], good + b"x"):
        with pytest.raises(ValueError):
            unpack_page(bad)


def test_page_after_and_ack(tmp_path):
    sp = make(tmp_path)
    for i in range(10):
        sp.add("f", 1000.0 + i, b"x%d" % i)
    page = sp.page("f", 0, 4, 10_000)
    assert [r[2] for r in page] == [b"x0", b"x1", b"x2", b"x3"]
    nxt = sp.page("f", page[-1][0], 100, 10_000)
    assert len(nxt) == 6
    assert sp.ack("f", page[-1][0]) == 4
    assert sp.stats()["frames"] == 6
    assert sp.page("f", 0, 100, 10_000)[0][2] == b"x4"


def test_age_cap(tmp_path):
    clock = Clock()
    sp = make(tmp_path, hours=1, clock=clock)
    sp.add("f", clock.t, b"old")
    sp.flush()
    clock.t += 7200
    sp.add("f", clock.t, b"new")
    sp.flush()
    assert [r[2] for r in sp.page("f", 0, 10, 10_000)] == [b"new"]


def test_byte_cap_drops_oldest(tmp_path):
    sp = Spool(str(tmp_path / "b.db"), 10_000, 3600 * 72, Clock())
    for i in range(300):
        sp.add("f", 1000.0, bytes([i % 256]) * 100)
    sp.flush()
    st = sp.stats()
    assert st["bytes"] <= 10_000 and st["frames"] > 0
    assert sp.page("f", 0, 1, 10_000)[0][2] != bytes([0]) * 100          # the first frame is gone, newest kept


def test_survives_restart(tmp_path):
    sp = make(tmp_path)
    sp.add("f", 1000.0, b"keep")
    sp.close()
    sp2 = make(tmp_path)
    assert [r[2] for r in sp2.page("f", 0, 10, 10_000)] == [b"keep"]
    assert sp2.stats()["bytes"] == 4


def test_oversize_frame_and_disabled_are_counted_not_fatal(tmp_path):
    sp = Spool(str(tmp_path / "c.db"), 50, 3600, Clock())
    sp.add("f", 1000.0, b"x" * 100)
    assert sp.stats()["dropped"] == 1 and sp.stats()["frames"] == 0


def test_link_decision_needs_both_signals_and_unknown_counts_as_up():
    import edge_udp_ingress_bridge as b
    def boom():
        raise RuntimeError
    assert b.link_decision(True, lambda: True) is True
    assert b.link_decision(True, lambda: False) is False       # a neighbour edge's session while the gateway is gone
    assert b.link_decision(False, lambda: True) is False
    assert b.link_decision(None, lambda: False) is False       # admin space unreadable: the match decides
    assert b.link_decision(None, boom) is True                 # nothing readable: never spool on a guess


def _block(category, body=b"\x00\x00\x00"):
    return bytes([category]) + (len(body) + 3).to_bytes(2, "big") + body


def test_spool_is_default_deny_for_radar_and_unknown_content():
    import edge_udp_ingress_bridge as b
    ok = lambda d, proto: b.spoolable(d, proto, "")
    # ASTERIX: only the listed track categories; any radar, unknown or malformed block withholds the whole datagram
    for cat in (21, 48, 62, 129):
        assert ok(_block(cat), "asterix"), cat
    for cat in (1, 2, 8, 10, 20, 34, 240, 99):
        assert not ok(_block(cat), "asterix"), cat
    assert not ok(_block(21) + _block(34), "asterix")
    assert not ok(_block(21)[:-1], "asterix") and not ok(b"", "asterix")
    # JSON / CoT / NVG: a site or polar word anywhere withholds it
    assert ok(b'{"uid":"t1","lat":54.1,"lon":24.2}', "json")
    assert ok(b'<event uid="a" type="a-f-G"><point lat="54" lon="24"/></event>', "cot")
    for bad in (b'{"range_nm":12}', b'{"Azimuth_deg":1}', b'{"site":[54,24]}', b'{"radar":{"lat":54}}', b'{"x":"Radar-1"}',
                b'<event uid="R1"><detail><remarks>polar plot</remarks></detail></event>', b'<nvg><circle coverage="1"/></nvg>',
                b'{"sac":1,"sic":2}', b'{"cart_x_m":1}', b'{"theta_deg":1}'):
        assert not ok(bad, "json"), bad
    assert ok(b'{"note":"website opposite"}', "json")
    assert not b.spoolable(b"anything", "unknown", "")


def test_only_clean_json_track_views_are_spooled():
    import json as _json
    import edge_udp_ingress_bridge as b
    root = "XX/UNIT/SP-C-edge"
    good = _json.dumps({"uid": "t1", "lat_deg": 54.1, "lon_deg": 24.2, "speed_ms": 200, "heading_deg": 90}).encode()
    ok = lambda key, payload=good: b.track_spoolable(key, payload, root)
    assert ok(root + "/air/asterix/unknown/aircraft/a/1/tracks/v1")
    # not under this root, not a track view, a typed/raw view, a control or admin key, empty or oversized or not an object
    assert not ok("XX/UNIT/other/air/x/y/z/1/tracks/v1")
    assert not ok(root + "/air/x/y/z/1/status")
    for view in ("sapient", "proto", "raw"):
        assert not ok(root + "/air/x/y/z/1/{}/tracks/v1".format(view)), view
    for seg in ("raw", "ctl", "_meta", "_history", "_backfill", "@adv"):
        assert not ok(root + "/{}/a/b/1/tracks/v1".format(seg)), seg
    assert not ok(root + "/air/x/y/z/1/tracks/v1", b"") and not ok(root + "/air/x/y/z/1/tracks/v1", b"[1]")
    assert not ok(root + "/air/x/y/z/1/tracks/v1", b"x" * (b.SPOOL_TRACKS_MAX_BYTES + 1))
    # a view that still carries the radar's site or polar fields is refused again, here
    for field in ("range_nm", "azimuth_deg", "site_lat", "coverage_rho_start_nm"):
        assert not ok(root + "/air/x/y/z/1/tracks/v1", _json.dumps({"lat": 1, "lon": 2, field: 3}).encode()), field
