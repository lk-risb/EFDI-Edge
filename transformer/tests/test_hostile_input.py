"""Inputs an attacker controls must not stall a feed (security audit 2026-12-18)."""
import time
import xml.etree.ElementTree as ET

import pytest

from protocols.vendors.nffi import nffi
from protocols.vendors.random import edge_raw, tak_transport


def test_xml_sniffers_do_not_backtrack_on_many_comments():
    payload = b"<!---->" * 300 + b"!"          # the old pattern needed about 2 s for 24 comments, doubling every 2
    start = time.monotonic()
    assert edge_raw.classify(payload) is None
    assert nffi.sniff(payload) is None
    assert time.monotonic() - start < 0.5


def test_xml_sniffers_still_skip_prolog_and_comments():
    assert edge_raw.classify(b'<?xml version="1.0"?>\n<!-- a --->\n<!-- b - c -->\n<event uid="x"/>') == "cot"
    assert edge_raw.classify(b"<nvg/>") == "nvg"
    assert nffi.sniff(b"<!-- x --><n:NFFIMessage/>") is not None


def test_tak_sender_drops_characters_xml_and_utf8_cannot_carry():
    event = '<event uid="x"><detail><contact callsign="A\x0bB\ud800C"/></detail></event>'
    wire = (tak_transport._XML_FORBIDDEN.sub("", event) + "\n").encode("utf-8")      # what TcpSender sends
    assert ET.fromstring(wire).find("detail/contact").get("callsign") == "ABC"


def test_no_listener_route_accepts_any_sender_by_default():
    """A listener reads loopback only until its `<X>_ALLOW` list names the senders: an open CAT-034 port let anyone move a radar site."""
    import json
    import pathlib
    def opened(node):
        if isinstance(node, dict):
            return node.get("open") is True or any(opened(v) for v in node.values())
        return isinstance(node, list) and any(opened(v) for v in node)
    for path in pathlib.Path(__file__).resolve().parents[1].joinpath("protocols").rglob("*.route.json"):
        assert not opened(json.loads(path.read_text())), path


def test_a_small_4607_message_cannot_ask_for_a_million_reports():
    import struct
    import time
    from protocols.vendors.stanag import stanag
    # a dwell with an empty existence mask and target_count 65535: a report then takes no bytes at all
    dwell = b"\x02" + struct.pack(">I", 60) + bytes(8) + struct.pack(">hHBH", 0, 0, 0, 0xFFFF) + bytes(40)
    message = b"30" + struct.pack(">I", 32 + 1000 * len(dwell)) + bytes(26) + dwell * 1000
    start = time.monotonic()
    header, tracks = stanag._4607_decode_packet(message)
    assert tracks == [] and time.monotonic() - start < 1.0
    one_byte = b"\x02" + struct.pack(">I", 60_000) + struct.pack(">Q", 1 << stanag._4607_D32["unc_height"]) + struct.pack(">hHBH", 0, 0, 0, 0xFFFF) + bytes(59_940)
    message = b"30" + struct.pack(">I", 32 + len(one_byte)) + bytes(26) + one_byte
    assert len(stanag._4607_decode_packet(message)[1]) <= stanag._4607_MAX_REPORTS


@pytest.mark.parametrize("field, value, published", [
    ("lat_deg", "NaN", False), ("lon_deg", "Infinity", False), ("lat_deg", "91", False), ("lon_deg", "-181", False), ("lat_deg", "1e999", False),
    ("speed_ms", "NaN", True), ("alt_m", "-Infinity", True), ("speed_ms", "12.5", True)])
def test_a_number_that_is_none_is_never_published(field, value, published):
    import json
    from types import SimpleNamespace
    from translator import engine
    wild = SimpleNamespace(decode=lambda data, origin: [(json.loads(data), {})])
    text = '{"uid": "a", ' + ('"lat_deg": 54.7, ' if field != "lat_deg" else "") + ('"lon_deg": 25.3, ' if field != "lon_deg" else "") + '"%s": %s}' % (field, value)
    out = engine.process({"protocol": "x", "input": "{root}/raw/x/**", "output": "{root}/air/x"}, "r/raw/x/y", text.encode(), "r", {}, wild)
    assert bool(out) is published
    for _, record in out:
        json.dumps(record, allow_nan=False)
        assert record.get(field) == (12.5 if value == "12.5" else None)


def test_one_bad_message_does_not_end_a_sensors_connection():
    from types import SimpleNamespace
    from translator import engine
    seen = []

    def decode(data, origin):
        if data == b"bad":
            raise KeyError("a decoder bug")
        return [({"uid": data.decode(), "lat_deg": 1.0, "lon_deg": 1.0}, {})]
    source = engine.TcpSource.__new__(engine.TcpSource)
    import threading
    source.lock, source.kind, source.name = threading.Lock(), "tcp_listen", "x"
    source.route = {"protocol": "x", "input": "x", "output": "{root}/air/x"}
    source.protocol, source.root, source.stages, source.transforms, source.session, source.message = SimpleNamespace(decode=decode), "r", {}, {}, None, None
    source.io = {"publish_dual": lambda session, topic, record, *a, **k: seen.append(record["uid"])}
    for data in (b"one", b"bad", b"two"):
        source.handle(source.protocol, bytearray(), data, "sensor", None)
    assert seen == ["one", "two"]
