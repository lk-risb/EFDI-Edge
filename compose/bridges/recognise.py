"""What a datagram is, by its content: used by the data relay (edge_udp_ingress_bridge.py) and by the search for ports (scripts/port_search.py).
Standard library only, so that it also answers before anything is installed."""
import json
import re
import struct


def split_asterix_datagram(datagram: bytes) -> list[tuple[int, bytes]]:
    """Return ``(category, complete_frame)`` entries or reject the datagram."""
    if not datagram:
        raise ValueError("empty datagram")
    frames = []
    offset = 0
    while offset < len(datagram):
        if len(datagram) - offset < 3:
            raise ValueError("trailing bytes shorter than an ASTERIX header")
        category = datagram[offset]
        length = struct.unpack_from(">H", datagram, offset + 1)[0]
        if length < 3:
            raise ValueError("invalid ASTERIX frame length {}".format(length))
        end = offset + length
        if end > len(datagram):
            raise ValueError("ASTERIX frame length exceeds datagram")
        frames.append((category, datagram[offset:end]))
        offset = end
    return frames


def dispatch_asterix(datagram: bytes, categories) -> tuple[str, list[tuple[str, bytes]]]:
    """(profile, [(topic suffix, frame)]) for an ASTERIX datagram; raises ValueError if it is not one."""
    frames = split_asterix_datagram(datagram)
    profile = ",".join("cat{}".format(category) for category, _frame in frames)
    return profile, [("raw/asterix/cat{}".format(category), frame) for category, frame in frames
                     if categories is None or category in categories]


_XML_ROOT = re.compile(rb"^\s*(?:\xef\xbb\xbf)?\s*(?:<\?xml[^>]*\?>\s*)?(?:<!--(?:[^-]|-(?!->))*-->\s*)*<(?:[A-Za-z_][\w.-]*:)?([A-Za-z_][\w.-]*)", re.S)


def _xml_labeller(root_name: str):
    """A dispatcher that only names the protocol (the envelope's protocol field) from the first XML element; the datagram is not parsed,
    checked or routed anywhere else: the gateway does that, and the raw copy on raw/udp/ingress is what it reads."""
    def dispatch(datagram: bytes, _categories) -> tuple[str, list[tuple[str, bytes]]]:
        match = _XML_ROOT.match(datagram[:2048])
        if not match or match.group(1).decode("ascii", "replace").lower() != root_name:
            raise ValueError("not <{}>".format(root_name))
        return "", []
    return dispatch


def dispatch_json(datagram: bytes, _categories) -> tuple[str, list[tuple[str, bytes]]]:
    """Names a datagram that is one JSON object or array (an Aaronia RTSA export, for one) as json; only the label, nothing is routed on."""
    text = datagram.strip()
    if not text or text[:1] not in (b"{", b"["):
        raise ValueError("not JSON")
    try:
        json.loads(text)
    except (ValueError, RecursionError) as exc:      # thousands of brackets in one datagram must not end the relay
        raise ValueError("not JSON") from exc
    return "", []


# name -> function(datagram, asterix categories) returning (profile, [(topic suffix, payload)]); more protocols go here.
DISPATCHERS = {"asterix": dispatch_asterix, "cot": _xml_labeller("event"), "nvg": _xml_labeller("nvg"), "json": dispatch_json}
