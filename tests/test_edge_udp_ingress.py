import importlib.util
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1] / "compose"
sys.path[:0] = [str(ROOT), str(ROOT / "control"), str(ROOT / "bridges")]

import edge_udp_ingress_bridge as bridge  # noqa: E402


def test_asterix_datagram_with_two_blocks_is_split_per_category():
    datagram = bytes([48, 0, 5, 1, 2]) + bytes([34, 0, 4, 9])
    profile, routed = bridge.dispatch_asterix(datagram, None)
    assert profile == "cat48,cat34"
    assert [suffix for suffix, _ in routed] == ["raw/asterix/cat48", "raw/asterix/cat34"]


def test_category_filter_limits_routing_not_profile():
    datagram = bytes([48, 0, 5, 1, 2]) + bytes([34, 0, 4, 9])
    profile, routed = bridge.dispatch_asterix(datagram, frozenset({48}))
    assert profile == "cat48,cat34"
    assert [suffix for suffix, _ in routed] == ["raw/asterix/cat48"]


@pytest.mark.parametrize("payload", [b"", b"<event/>", bytes([48, 0, 9, 1])])
def test_non_asterix_is_rejected_by_the_dispatcher(payload):
    with pytest.raises(ValueError):
        bridge.dispatch_asterix(payload, None)


def test_dispatchers_empty_means_plain_dump_and_unknown_is_an_error():
    assert bridge.parse_dispatchers("") == ()
    assert bridge.parse_dispatchers(" ASTERIX ") == ("asterix",)
    with pytest.raises(ValueError):
        bridge.parse_dispatchers("modbus")


def test_envelope_keeps_the_bytes_unchanged_for_unknown_protocol():
    payload = b"<event version='2.0'/>"
    envelope = bridge.envelope_for(payload, "192.168.1.5", 4000, 7, "unknown", "", 1.5)
    assert envelope.payload == payload
    assert envelope.protocol == "unknown"
    assert not envelope.HasField("profile")
    assert envelope.source_address == "192.168.1.5:4000"
    assert envelope.sequence == 7


def test_cot_and_nvg_datagrams_are_labelled_and_other_xml_is_not():
    assert bridge.DISPATCHERS["cot"](b'<?xml version="1.0"?><event uid="x"/>', None) == ("", [])
    assert bridge.DISPATCHERS["nvg"](b"<nvg><point/></nvg>", None) == ("", [])
    for dispatcher, payload in (("cot", b"<nvg/>"), ("nvg", b"<event/>"), ("cot", b"hello"), ("cot", bytes([48, 0, 5, 1, 2]))):
        with pytest.raises(ValueError):
            bridge.DISPATCHERS[dispatcher](payload, None)


def test_json_dispatcher_labels_only_json():
    import edge_udp_ingress_bridge as b
    assert b.DISPATCHERS["json"](b'{"freq": 2.4e9}', None) == ("", [])
    assert b.DISPATCHERS["json"](b"[1, 2]", None) == ("", [])
    for bad in (b"", b"{oops", b"<event/>", b"\x30\x00\x03"):
        try:
            b.DISPATCHERS["json"](bad, None)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_gate_stays_shut_until_the_first_signed_command_is_accepted(tmp_path):
    counter = tmp_path / "edge-control.counter"
    gate = bridge.EnrollGate(required=True, path=str(counter))
    assert not gate.is_open(now=100.0)
    counter.write_text("0")
    assert not gate.is_open(now=102.0)             # a zero counter is not an accepted command
    counter.write_text("7")
    assert gate.is_open(now=104.0)
    counter.write_text("")
    assert gate.is_open(now=200.0)                 # a counter that is being written does not close it
    held = tmp_path / "edge-control.held"
    held.touch()
    assert not gate.is_open(now=202.0)             # the gateway removed this router
    held.unlink()
    assert gate.is_open(now=204.0)                 # and approved it again


@pytest.mark.parametrize("mode", ["gateway", "t2", ""])
def test_no_setting_opens_the_gate_of_a_router_in_a_stack(monkeypatch, mode):
    """EDGE_REQUIRE_ENROLLED=0 is what scripts/edge.py wrote before: such a router waits for the gateway too once it is updated."""
    monkeypatch.setenv("EDGE_REQUIRE_ENROLLED", "0")
    monkeypatch.setenv("EDGE_MODE", mode)
    fresh = importlib.util.spec_from_file_location("fresh_ingress", bridge.__file__)
    module = importlib.util.module_from_spec(fresh)
    fresh.loader.exec_module(module)
    assert not module.EnrollGate(path="/nonexistent").is_open()


def test_a_crafted_comment_cannot_stop_the_intake():
    """The root-element pattern once backtracked without end on repeated `<!--`: one datagram from an allowed sender stopped every sensor."""
    import time
    dispatch = bridge._xml_labeller("event")
    for hostile in (b"<!---->" * 292, b"<!--" * 511, b"<!---->" * 100 + b"<!--" * 300, b"<?xml " + b"<!-- -->" * 255):
        start = time.monotonic()
        with pytest.raises(ValueError):
            dispatch(hostile, None)
        assert time.monotonic() - start < 0.5
    assert dispatch(b"<?xml version='1.0'?>\n<!-- a - b --> <!-- c -->\n<event uid='x'/>", None) == ("", [])
