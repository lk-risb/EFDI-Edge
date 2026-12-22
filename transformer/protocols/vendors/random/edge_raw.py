"""Raw datagrams from an EFDI-Edge router, made safe to hand to a C2 system.

An edge router relays every datagram unchanged on <edge root>/raw/udp/ingress. CoT (Cursor on Target) is what TAK speaks and NVG is what a
SitaWare feed carries, so the gateway can pass them on without a translator, but they come from a LAN the gateway does not control: this
module is the one place that decides whether a datagram is CoT or NVG, parses it with defusedxml (no DTDs, no entities), checks it, and
tags where it came from. Anything that fails a check raises EdgeRawError and is dropped by the caller, never forwarded.
"""

from __future__ import annotations

import hashlib
import math
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException

MAX_BYTES = 64 * 1024
MAX_NVG_ITEMS = 500
MAX_COT_LIFE = timedelta(days=7)
NVG_NS = "https://tide.act.nato.int/schemas/2012/10/nvg"
NVG_VERSION = "2.0.2"

_FIRST_ELEMENT = re.compile(
    rb"^\s*(?:\xef\xbb\xbf)?\s*(?:<\?xml[^>]*\?>\s*)?(?:<!--(?:[^-]|-(?!->))*-->\s*)*<(?:[A-Za-z_][\w.-]*:)?([A-Za-z_][\w.-]*)", re.S
)
_COT_TYPE = re.compile(r"^[A-Za-z0-9.\-]{1,64}$")
_KEY = re.compile(r"^[\w.:/#@-]{1,200}$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class EdgeRawError(ValueError):
    """The datagram is not safe or valid CoT/NVG. The message says why, for the log."""


def classify(payload: bytes) -> str | None:
    """'cot' or 'nvg' from the first XML element, or None for anything else (ASTERIX, binary, other XML)."""
    match = _FIRST_ELEMENT.match(payload[:2048])
    if not match:
        return None
    name = match.group(1).decode("ascii", "replace").lower()
    return {"event": "cot", "nvg": "nvg"}.get(name)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _parse(payload: bytes) -> ET.Element:
    if len(payload) > MAX_BYTES:
        raise EdgeRawError("datagram larger than {} bytes".format(MAX_BYTES))
    try:
        return SafeET.fromstring(payload, forbid_dtd=True)      # a DOCTYPE is refused outright: CoT is now forwarded as received, so it must not carry one
    except (SafeET.ParseError, DefusedXmlException, ValueError) as exc:
        raise EdgeRawError("not well-formed XML, or it uses a DTD/entity: {}".format(str(exc)[:80])) from exc


def _time(value: str | None, name: str) -> datetime:
    if not value:
        raise EdgeRawError("missing {}".format(name))
    text = value.strip().replace("Z", "+00:00")
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError as exc:
        raise EdgeRawError("bad {} {!r}".format(name, value[:40])) from exc
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def _number(value: str | None, name: str, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise EdgeRawError("bad {} {!r}".format(name, (value or "")[:20])) from exc
    if not math.isfinite(number) or not low <= number <= high:
        raise EdgeRawError("{} out of range".format(name))
    return number


def check_cot(payload: bytes) -> bytes:
    """The same CoT bytes, after the checks: nothing is changed. A datagram that fails a check raises EdgeRawError and is dropped, so what reaches TAK is exactly
    what the sensor sent (byte for byte, no re-serialising, no tag, no changed remarks). Which edge it came from is the caller's to count and log, not the XML's."""
    root = _parse(payload)
    if _local(root.tag) != "event":
        raise EdgeRawError("root element is not <event>")
    uid = root.get("uid", "")
    if not uid or len(uid) > 128 or _CONTROL.search(uid):
        raise EdgeRawError("missing or invalid uid")
    if not _COT_TYPE.match(root.get("type", "")):
        raise EdgeRawError("missing or invalid type")
    start = _time(root.get("start") or root.get("time"), "start")
    stale = _time(root.get("stale"), "stale")
    if stale <= start or stale - start > MAX_COT_LIFE:
        raise EdgeRawError("stale must be after start and within {} days".format(MAX_COT_LIFE.days))
    _time(root.get("time"), "time")
    point = root.find("point")
    if point is None:
        raise EdgeRawError("no <point>")
    _number(point.get("lat"), "lat", -90.0, 90.0)
    _number(point.get("lon"), "lon", -180.0, 180.0)
    if point.get("hae") is not None:
        _number(point.get("hae"), "hae", -1e5, 1e8)
    return payload


def check_nvg(payload: bytes) -> bytes:
    """The same NVG document bytes, after the checks (size, safe XML without a DTD, an `<nvg>` root with 1 to MAX_NVG_ITEMS items): nothing is changed, so the document can
    be served exactly as the sensor sent it. A document that fails raises EdgeRawError."""
    root = _parse(payload)
    if _local(root.tag) != "nvg":
        raise EdgeRawError("root element is not <nvg>")
    count = len(list(root))
    if not count:
        raise EdgeRawError("empty NVG document")
    if count > MAX_NVG_ITEMS:
        raise EdgeRawError("more than {} NVG items".format(MAX_NVG_ITEMS))
    return payload


def feed_name(source: str) -> str:
    """The path segment under which an edge router's own NVG document is served: the last part of its topic root, reduced to letters, digits and `._-`."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", source.rstrip("/").rsplit("/", 1)[-1]).strip("-.")
    return name[:64] or "edge"


def parse_nvg(payload: bytes) -> list[tuple[str, str]]:
    """[(key, one-item <nvg> document)] for a raw NVG document. The key is the item's uri, else a hash, so a re-sent item replaces itself."""
    root = _parse(payload)
    if _local(root.tag) != "nvg":
        raise EdgeRawError("root element is not <nvg>")
    children = list(root)
    if not children:
        raise EdgeRawError("empty NVG document")
    if len(children) > MAX_NVG_ITEMS:
        raise EdgeRawError("more than {} NVG items".format(MAX_NVG_ITEMS))
    ET.register_namespace("", NVG_NS)
    items = []
    for child in children:
        for element in child.iter():
            if not element.tag.startswith("{"):
                element.tag = "{%s}%s" % (NVG_NS, element.tag)
        uri = child.get("uri", "")
        key = uri if _KEY.match(uri) else hashlib.sha1(ET.tostring(child)).hexdigest()[:16]
        wrapper = ET.Element("{%s}nvg" % NVG_NS, {"version": NVG_VERSION})
        wrapper.append(child)
        items.append((key, ET.tostring(wrapper, encoding="unicode")))
    return items


class TokenBucket:
    """A flood from one edge router must not become a flood into TAK or SitaWare: `rate` datagrams per second, `burst` at once."""

    def __init__(self, rate: float, burst: float | None = None, clock=time.monotonic):
        self.rate = max(rate, 0.001)
        self.burst = burst if burst is not None else max(rate, 1.0)
        self._tokens = self.burst
        self._clock = clock
        self._last = clock()
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            now = self._clock()
            self._tokens = min(self.burst, self._tokens + (now - self._last) * self.rate)
            self._last = now
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return True
            return False


def parse_roots(value: str) -> list[str]:
    """The edge routers to accept, from EDGE_RAW_ROOTS: comma-separated topic roots such as XX/UNIT/SITE-A-EDGE. Empty = none."""
    roots = []
    for item in (value or "").split(","):
        item = item.strip().strip("/")
        if not item:
            continue
        if (not re.fullmatch(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*", item)
                or any(set(segment) == {"."} for segment in item.split("/"))):
            raise ValueError("invalid edge root {!r} (segments of letters, digits, . _ - separated by /; no wildcards)".format(item))
        roots.append(item)
    return roots
