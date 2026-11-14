#!/usr/bin/env python3
"""UDP dump port: every datagram that arrives on one LAN port goes into Zenoh unchanged, whatever it is.

This is the edge router's whole data path. Nothing here decodes a payload; the zenoh-gateway does that.

  <topic root>/raw/udp/ingress     every datagram, in a RawEnvelope (efdi.data.v2): the bytes, source address, time, sequence number.
                                   CoT, NVG, ASTERIX or anything else is here, with protocol "unknown" unless a dispatcher below claims it.

Optional dispatchers (UDP_INGRESS_DISPATCH, comma-separated; empty = plain dump) additionally publish a datagram the dispatcher
recognises, still unchanged, on a topic the gateway already consumes:

  asterix   when the whole datagram is consecutive ASTERIX data blocks whose lengths add up exactly, each block on
            <topic root>/raw/asterix/cat<category> (ASTERIX_CATEGORIES limits which; default all)

cot / nvg  label a CoT <event> or an NVG <nvg> document as such in the envelope's protocol field (the datagram itself is not parsed)

A new protocol is one more entry in DISPATCHERS. The topic root is <namespace prefix>/<this router's namespace>, for example
XX/UNIT/SITE-A-EDGE. Same raw topics as bridges/vendors/random/udp_ingress_bridge.py in the parent EFDI repo, so the gateway
treats this router's data like any pod's.
"""

import argparse
import ipaddress
import json
import os
import re
import socket
import struct
import time

import zenoh

from namespace_prefix import topic_root
from protocols.gateway import open_session
from protocols.raw_envelope import FULL_NAME, RawEnvelope
from protocols.vendors.random.spool_wire import pack_page

MAX_DATAGRAM = 65_535
# EDGE_BUFFER_SAMPLES (default 5000): each data publisher keeps its last N samples in memory and numbers them, so a gateway whose link was cut can ask for
# what it missed once the link is back (the gateway side: EFDI_RECOVER_RAW, on by default there). The cache is RAM only: N samples per topic, so how long a
# cut it covers is N divided by the datagram rate (5000 at 50 datagrams/s is 100 s), and a restart of the pod empties it. 0 gives the plain publisher, where a
# datagram that cannot go out is dropped.
BUFFER_SAMPLES = int(os.environ.get("EDGE_BUFFER_SAMPLES", "5000") or 0)
# EDGE_BUFFER_MAX_DATAGRAM (default 4096): the cache counts samples, not bytes, so 5000 samples of 64 KiB would be 320 MB on a small router. A sample larger
# than this goes out on a plain publisher instead: it still reaches the gateway, it is just not kept for recovery. Worst case per topic: samples x this.
BUFFER_MAX_DATAGRAM = int(os.environ.get("EDGE_BUFFER_MAX_DATAGRAM", "4096") or 0)

# EDGE_REQUIRE_ENROLLED (default on): sensor data stays on this box until the gateway has said hello. A certificate alone is not enough to send: the
# gateway must have listed this router (it then generates the ACL and starts its signed status polling), and the first command edge-control accepts from it
# writes edge-control.counter. Until that file holds a counter, datagrams are dropped and counted, not published. 0 turns the gate off.
REQUIRE_ENROLLED = os.environ.get("EDGE_REQUIRE_ENROLLED", "1") != "0"
STATE_DIR = os.environ.get("POD_STATE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "control", "state"))
ENROLLED_FILE = os.path.join(STATE_DIR, "edge-control.counter")        # the same file edge_control.py writes on every accepted command


class EnrollGate:
    """Open once the gateway's first signed command has been accepted. Checks the file at most once a second; stays open for good after that."""

    def __init__(self, required: bool = REQUIRE_ENROLLED, path: str = ENROLLED_FILE):
        self.required, self.path, self.dropped, self._open, self._checked = required, path, 0, not required, 0.0

    def is_open(self, now: float | None = None) -> bool:
        if self._open:
            return True
        now = time.time() if now is None else now
        if now - self._checked >= 1.0:
            self._checked = now
            try:
                self._open = int(open(self.path).read().strip() or 0) > 0
            except (OSError, ValueError):
                pass
        return self._open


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


_XML_ROOT = re.compile(rb"^\s*(?:\xef\xbb\xbf)?\s*(?:<\?xml[^>]*\?>\s*)?(?:<!--.*?-->\s*)*<(?:[A-Za-z_][\w.-]*:)?([A-Za-z_][\w.-]*)", re.S)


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
    except ValueError as exc:
        raise ValueError("not JSON") from exc
    return "", []


# name -> function(datagram, asterix categories) returning (profile, [(topic suffix, payload)]); more protocols go here.
DISPATCHERS = {"asterix": dispatch_asterix, "cot": _xml_labeller("event"), "nvg": _xml_labeller("nvg"), "json": dispatch_json}


def parse_dispatchers(value: str) -> tuple[str, ...]:
    names = tuple(item.strip().lower() for item in value.split(",") if item.strip())
    unknown = [name for name in names if name not in DISPATCHERS]
    if unknown:
        raise ValueError("unknown dispatcher {} (known: {})".format(", ".join(unknown), ", ".join(sorted(DISPATCHERS)) or "none"))
    return names


def parse_categories(value: str) -> frozenset[int] | None:
    """None means every category; otherwise the listed ones."""
    value = value.strip().lower()
    if value in ("", "all", "*"):
        return None
    categories = set()
    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            category = int(item, 10)
        except ValueError as exc:
            raise ValueError("invalid ASTERIX category {!r}".format(item)) from exc
        if not 0 <= category <= 255:
            raise ValueError("ASTERIX category outside 0..255: {}".format(category))
        categories.add(category)
    if not categories:
        raise ValueError("at least one ASTERIX category is required (or 'all')")
    return frozenset(categories)


def parse_source_networks(values: list[str]) -> tuple[ipaddress.IPv4Network, ...]:
    networks = []
    for value in values:
        for item in value.split(","):
            item = item.strip()
            if not item:
                continue
            try:
                network = ipaddress.ip_network(item, strict=False)
            except ValueError as exc:
                raise ValueError("invalid allowed source {!r}".format(item)) from exc
            if not isinstance(network, ipaddress.IPv4Network):
                raise ValueError("only IPv4 sources are supported: {}".format(item))
            networks.append(network)
    return tuple(networks)


def source_allowed(source_ip: str, networks: tuple[ipaddress.IPv4Network, ...]) -> bool:
    if not networks:
        return True
    address = ipaddress.ip_address(source_ip)
    return any(address in network for network in networks)


def open_udp_socket(bind: str, port: int, multicast_group: str, multicast_interface: str):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((bind, port))
    if multicast_group:
        group = ipaddress.ip_address(multicast_group)
        interface = ipaddress.ip_address(multicast_interface)
        if not isinstance(group, ipaddress.IPv4Address) or not group.is_multicast:
            sock.close()
            raise ValueError("multicast group must be an IPv4 multicast address")
        if not isinstance(interface, ipaddress.IPv4Address):
            sock.close()
            raise ValueError("multicast interface must be an IPv4 address")
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(str(group)) + socket.inet_aton(str(interface)))
    return sock


def envelope_for(datagram: bytes, source_ip: str, source_port: int, sequence: int, protocol: str, profile: str, now: float):
    envelope = RawEnvelope(
        received_timestamp=now,
        source="udp-ingress",
        protocol=protocol,
        transport="udp",
        source_address="{}:{}".format(source_ip, source_port),
        sequence=sequence,
        payload=datagram,
        content_type="application/octet-stream",
    )
    if profile:
        envelope.profile = profile
    return envelope


STREAMS_REPORT_S = 10                                 # seconds between stream reports (also sent while the port is quiet)
STREAMS_MAX = 32                                      # distinct (label, source) pairs kept, so a spoofed-source flood cannot grow this


def _declare(session, key: str, congestion_control, buffered: bool):
    if not buffered:
        return session.declare_publisher(key, congestion_control=congestion_control)
    import zenoh.ext
    return zenoh.ext.declare_advanced_publisher(
        session, key, congestion_control=congestion_control, cache=zenoh.ext.CacheConfig(max_samples=BUFFER_SAMPLES),
        sample_miss_detection=zenoh.ext.MissDetectionConfig(heartbeat=2.0), publisher_detection=True)


class _Publisher:
    """Buffered (advanced, bounded cache) for samples up to BUFFER_MAX_DATAGRAM bytes, plain for larger ones (memory: N samples of at most that size per key)."""

    def __init__(self, session, key: str, congestion_control):
        self._session, self._key, self._cc, self._plain = session, key, congestion_control, None
        self._buffered = _declare(session, key, congestion_control, True)

    def put(self, payload, **kwargs):
        if BUFFER_MAX_DATAGRAM and len(payload) > BUFFER_MAX_DATAGRAM:
            if self._plain is None:
                self._plain = _declare(self._session, self._key, self._cc, False)
            return self._plain.put(payload, **kwargs)
        return self._buffered.put(payload, **kwargs)

    def undeclare(self):
        for p in (self._buffered, self._plain):
            if p is not None:
                p.undeclare()


def declare_publisher(session, key: str, congestion_control):
    """A plain publisher, or with EDGE_BUFFER_SAMPLES a buffered one with a bounded cache and missed-sample detection (see _Publisher)."""
    if BUFFER_SAMPLES <= 0:
        return _declare(session, key, congestion_control, False)
    return _Publisher(session, key, congestion_control)


def _router_zid(session):
    """Zenoh ID of the router this pod is linked to; the gateway matches it to a card on the map."""
    try:
        return str(next(iter(session.info.routers_zid())))
    except Exception:
        return None


SPOOL_MB = int(os.environ.get("EDGE_SPOOL_MB", "256") or "0")          # 0 = no disk spool
SPOOL_HOURS = float(os.environ.get("EDGE_SPOOL_HOURS", "72") or "72")   # survive a 72 h cut
SPOOL_FEED = "raw/udp/ingress"
SPOOL_PROBE = "_meta/streams"      # a key the gateway always subscribes; the raw key is only subscribed by the C2 bridges that happen to run (checked: a gateway `**` alone does not match)
SPOOL_PAGE_FRAMES = 1000
SPOOL_PAGE_BYTES = 512 * 1024


def router_link_up(session):
    """True when the local router has a session to another router (the gateway, a swarm router or a mesh peer), False when it has none, None when
    the router's admin space cannot be read. Read from `@/<zid>/router` (`sessions[].whatami`); the sub-keys answer nothing in Zenoh 1.9.0 (checked on a real zenohd, 2026-11-14)."""
    try:
        for reply in session.get("@/*/router", timeout=1.0):
            if reply.ok is not None:
                return any(item.get("whatami") == "router" for item in json.loads(reply.ok.payload.to_string()).get("sessions", []))
    except Exception:
        pass
    return None


def link_decision(router_up, matching):
    """The link counts as up only when the local router has a router session AND somebody downstream still matches the probe key (`_meta/streams`). The session alone
    is wrong in a mesh: with the gateway down, a neighbour edge's session stays (checked in the rig with the real router template, 2026-11-14), so
    the spool would stay off during a real cut. The match alone can flicker when nothing subscribes; the gateway's console subscribes to `**`, so
    with a live path it always matches. A signal that cannot be read counts as up: the spool is a convenience, never a gate on live data."""
    try:
        matched = bool(matching())
    except Exception:
        matched = True
    return matched if router_up is None else (router_up and matched)


# What may go to the disk spool: default deny. The radar's own position must not reach edge flash or the gateway's history table (radar_privacy.py),
# and the datagram labels (protocol, profile) are only hints, so the content is checked too.
# ASTERIX: only categories whose records carry no radar site: 21 ADS-B, 62 system tracks, 129 UAS carry the target's own WGS-84 position, and 48 is a
# monoradar PLOT in polar coordinates (range and azimuth from a radar whose position is not in the frame), useless to place without the CAT-034 report.
# CAT-034 (the radar's own position, I034/120), the other monoradar categories (1, 2, 8), surface radar (10), multilateration (20), radar video (240)
# and any unknown category are not listed, so they are withheld.
SPOOL_ASTERIX_CATEGORIES = frozenset({21, 48, 62, 129})
# JSON, CoT and NVG: kept only when no word of a site, polar or coverage description appears anywhere in the bytes (keys, element or attribute names,
# values). Matching whole words (letters around it do not count, `_` and digits do): `range_nm`, `Radar-1`, `azimuth` match; `website` does not.
# Over-matching only costs a frame in a long cut, so the list is wide.
_SPOOL_SITE_WORDS = re.compile(
    rb"(?<![a-z])(?:radar|radars|site|sites|azimuth|azimut|rho|theta|range|ranges|sweep|polar|coverage|beam|bearing|cart|cartesian|"
    rb"sac|sic|ssr|psr|mode[_-]?s|cat0?(?:1|2|8|10|20|34|48)|cat240)(?![a-z])", re.I)


def spoolable(datagram: bytes, protocol: str, profile: str) -> bool:
    """Whether a datagram may be written to the disk spool. Everything not positively safe is refused (unknown protocols, an ASTERIX block of a
    category not in SPOOL_ASTERIX_CATEGORIES, a malformed block, any JSON/CoT/NVG that mentions a site or polar word)."""
    if protocol == "asterix":
        try:
            frames = split_asterix_datagram(datagram)
        except ValueError:
            return False
        return bool(frames) and all(category in SPOOL_ASTERIX_CATEGORIES for category, _frame in frames)
    if protocol in ("cot", "nvg", "json"):
        return _SPOOL_SITE_WORDS.search(datagram) is None
    return False


# What the translators of this edge publish (the JSON track views under this router's root), spooled while the link is down: the radar rule is
# applied by the translator (radar_site / radar_privacy remove the site and polar fields before anything is published), so what is kept here is
# exactly what would have gone to the gateway. Defence in depth: a view that still carries a polar or site field is refused again, and only the
# bare JSON view of a track is kept (never raw, ctl, _meta, _history, _backfill, the typed views or an admin key). A row is `<key>\n<json>`.
SPOOL_TRACKS_FEED = "tracks/v1"
SPOOL_TRACKS_MAX_BYTES = 256 * 1024
SPOOL_TRACKS_SKIP = frozenset({"raw", "ctl", "_meta", "_history", "_backfill"})
TRANSLATING_WINDOW_S = 120.0                         # raw ASTERIX is not spooled twice while this edge's translators are publishing tracks


def track_spoolable(key: str, payload: bytes, root: str) -> bool:
    from protocols.vendors.random.radar_privacy import SITE_STATUS_FIELDS, TRACK_POLAR_FIELDS
    from protocols.vendors.random.track_views import _FORMATS
    if not key.startswith(root + "/") or not key.endswith("/tracks/v1") or not payload or len(payload) > SPOOL_TRACKS_MAX_BYTES:
        return False
    parts = key[len(root) + 1:].split("/")
    if len(parts) < 3 or parts[-3] in _FORMATS or any(p in SPOOL_TRACKS_SKIP or p.startswith("@") or not p for p in parts):
        return False
    if payload[:1] != b"{":
        return False
    try:
        body = json.loads(payload)
    except ValueError:
        return False
    if not isinstance(body, dict):
        return False
    # lat_deg/lon_deg/speed_ms/heading_deg are in SITE_STATUS_FIELDS too (a status's own position) but every track has them: only the site-only ones count here
    site_only = tuple(f for f in SITE_STATUS_FIELDS if f not in ("lat_deg", "lon_deg", "speed_ms", "heading_deg"))
    return not any(field in body for field in TRACK_POLAR_FIELDS + site_only)


def open_spool():
    if SPOOL_MB <= 0:
        return None
    from edge_spool import Spool
    state = os.environ.get("POD_STATE_DIR", "") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "state")
    return Spool(os.environ.get("EDGE_SPOOL_DIR", os.path.join(state, "spool")) + "/spool.db", SPOOL_MB * 1024 * 1024, SPOOL_HOURS * 3600)


def serve_history(spool, session, root, feed=SPOOL_FEED):
    """Queryable `<root>/_history/<feed>?after=<seq>&limit=<n>[&ack=<seq>]`: a page of spooled frames (see spool_wire); `ack` deletes what the gateway stored."""
    def handle(query):
        params = {}
        for part in str(query.parameters).split(";"):
            name, _, value = part.partition("=")
            params[name] = value
        try:
            if params.get("ack"):
                spool.ack(feed, int(params["ack"]))
            rows = spool.page(feed, int(params.get("after") or 0), min(int(params.get("limit") or SPOOL_PAGE_FRAMES), SPOOL_PAGE_FRAMES), SPOOL_PAGE_BYTES)
            query.reply(query.key_expr, pack_page(rows), encoding=zenoh.Encoding.APPLICATION_OCTET_STREAM)
        except (ValueError, OSError):
            pass
    return session.declare_queryable("{}/_history/{}".format(root, feed), handle)


def run(args) -> None:
    categories = parse_categories(args.categories)
    dispatchers = parse_dispatchers(args.dispatch)
    allowed_sources = parse_source_networks(args.allow_source)
    sock = open_udp_socket(args.bind, args.port, args.multicast_group, args.multicast_interface)
    root = topic_root()
    if not root:
        raise SystemExit("topic root is empty: set PARTNER_NAMESPACE (and the namespace prefix) first")
    while True:
        try:
            session = open_session()
            break
        except Exception as exc:
            print("UDP ingress Zenoh connect failed: {} — retry in 10s".format(exc), flush=True)
            time.sleep(10)
    drop = zenoh.CongestionControl.DROP              # a slow uplink must never block the receive loop
    raw_publisher = declare_publisher(session, "{}/raw/udp/ingress".format(root), drop)
    spool = open_spool()
    probe, spool_queryable, link = None, None, {"up": True, "checked": 0.0}
    if spool is not None:
        probe = session.declare_publisher("{}/{}".format(root, SPOOL_PROBE))    # never written: tells whether the gateway still listens (it subscribes this key for every listed edge: api/backfill.py)
        spool_queryable = serve_history(spool, session, root)
        tracks_queryable = serve_history(spool, session, root, SPOOL_TRACKS_FEED)
        print("disk spool while the link is down: {} MB, {} h ({})".format(SPOOL_MB, SPOOL_HOURS, spool.path), flush=True)

    def link_is_up() -> bool:
        now = time.time()
        if now - link["checked"] >= 1.0:
            link["checked"] = now
            up = link_decision(router_link_up(session), lambda: probe.matching_status.matching)
            link["up"] = up
        return link["up"]

    tracks_seen = {"at": 0.0}
    tracks_sub = tracks_worker = None
    if spool is not None:
        import queue as _queue
        import threading as _threading
        pending = _queue.Queue(maxsize=10000)

        def on_track(sample) -> None:                # a Zenoh callback never touches the session: it only queues
            try:
                pending.put_nowait((str(sample.key_expr), bytes(sample.payload.to_bytes()), time.time()))
            except _queue.Full:
                spool.dropped += 1

        def track_worker() -> None:
            while True:
                item = pending.get()
                if item is None:
                    return
                key, payload, when = item
                if not track_spoolable(key, payload, root):
                    continue
                tracks_seen["at"] = when
                if not link_is_up():
                    spool.add(SPOOL_TRACKS_FEED, when, key.encode() + b"\n" + payload)

        tracks_worker = _threading.Thread(target=track_worker, name="spool-tracks", daemon=True)
        tracks_worker.start()
        tracks_sub = session.declare_subscriber("{}/**/tracks/v1".format(root), on_track)

    publishers = {}                                  # topic suffix -> publisher, created when first needed

    def publisher_for(suffix: str):
        if suffix not in publishers:
            publishers[suffix] = declare_publisher(session, "{}/{}".format(root, suffix), drop)
        return publishers[suffix]

    if BUFFER_SAMPLES:
        print("buffering the last {} samples per topic for a gateway that was cut off".format(BUFFER_SAMPLES), flush=True)
    print("UDP dump port {}:{} -> {}/raw/udp/ingress; dispatchers: {}{}".format(
        args.bind, args.port, root, ",".join(dispatchers) or "none (plain dump)",
        "; ASTERIX categories: " + ("all" if categories is None else ",".join(str(c) for c in sorted(categories)))
        if "asterix" in dispatchers else ""), flush=True)
    if args.multicast_group:
        print("multicast group={} interface={}".format(args.multicast_group, args.multicast_interface), flush=True)
    if allowed_sources:
        print("allowed sources={}".format(",".join(str(n) for n in allowed_sources)), flush=True)
    streams = {}                                     # (label, source ip) -> [datagrams, bytes]; published as JSON for the gateway's map
    router_zid = _router_zid(session)
    stats_publisher = session.declare_publisher("{}/_meta/streams".format(root), congestion_control=drop)
    last_report = 0.0
    gate = EnrollGate()
    if gate.required:
        print("waiting for the gateway: datagrams are dropped until the first signed command is accepted ({})".format(ENROLLED_FILE), flush=True)

    def report_streams():
        nonlocal last_report
        last_report = time.time()
        report = {"router_zid": router_zid, "port": args.port, "at": last_report,
                  "waiting_for_gateway": not gate.is_open(), "dropped_unenrolled": gate.dropped,
                  "spool": spool.stats() if spool is not None else None,
                  "streams": [{"label": label, "source": source, "datagrams": counts[0], "bytes": counts[1]}
                              for (label, source), counts in sorted(streams.items())[:STREAMS_MAX]]}
        stats_publisher.put(json.dumps(report, separators=(",", ":")).encode(), encoding=zenoh.Encoding.APPLICATION_JSON)

    sock.settimeout(STREAMS_REPORT_S)                # a quiet port still reports, so the gateway sees the rate fall to zero
    try:
        sequence = 0
        while True:
            try:
                datagram, address = sock.recvfrom(MAX_DATAGRAM)
            except socket.timeout:
                report_streams()
                continue
            source_ip = address[0]
            if not source_allowed(source_ip, allowed_sources):
                if args.verbose:
                    print("UDP rejected source", source_ip, flush=True)
                continue
            if not gate.is_open():
                gate.dropped += 1
                if gate.dropped == 1 or gate.dropped % 1000 == 0:
                    print("not enrolled yet: dropped {} datagram(s) (EDGE_REQUIRE_ENROLLED)".format(gate.dropped), flush=True)
                continue
            sequence += 1
            protocol, profile, routed = "unknown", "", []
            for name in dispatchers:
                try:
                    profile, routed = DISPATCHERS[name](datagram, categories)
                except ValueError:
                    continue
                protocol = name
                break
            if args.verbose:
                print("UDP {} bytes from {}:{} protocol={}{}".format(
                    len(datagram), source_ip, address[1], protocol, " " + profile if profile else ""), flush=True)
            if len(streams) < STREAMS_MAX or (protocol, source_ip) in streams:
                counts = streams.setdefault((protocol, source_ip), [0, 0])
                counts[0] += 1
                counts[1] += len(datagram)
            if time.time() - last_report >= STREAMS_REPORT_S:
                report_streams()
            envelope = envelope_for(datagram, source_ip, address[1], sequence, protocol, profile, time.time())
            body = envelope.SerializeToString()
            raw_publisher.put(body, encoding=zenoh.Encoding.APPLICATION_PROTOBUF.with_schema(FULL_NAME))
            if spool is not None and not link_is_up():
                if protocol == "asterix" and time.time() - tracks_seen["at"] < TRANSLATING_WINDOW_S:
                    spool.superseded += 1            # this edge's translators publish these as tracks, which are spooled instead
                elif spoolable(datagram, protocol, profile):
                    spool.add(SPOOL_FEED, envelope.received_timestamp or time.time(), body)
                else:
                    spool.withheld += 1
            for suffix, payload in routed:
                publisher_for(suffix).put(payload, encoding=zenoh.Encoding.APPLICATION_OCTET_STREAM)
    except KeyboardInterrupt:
        pass
    finally:
        sock.close()
        raw_publisher.undeclare()
        if spool is not None:
            tracks_sub.undeclare()
            pending.put(None)
            tracks_queryable.undeclare()
            spool_queryable.undeclare()
            probe.undeclare()
            spool.close()
        for publisher in publishers.values():
            publisher.undeclare()
        session.close()


def main() -> None:
    env = os.environ.get
    parser = argparse.ArgumentParser(description="UDP dump port: relay every datagram into Zenoh, unchanged")
    parser.add_argument("--bind", default=env("UDP_INGRESS_BIND", "0.0.0.0"), help="local address to listen on; the router's LAN address keeps it off the WAN side")
    parser.add_argument("--port", type=int, default=int(env("UDP_INGRESS_PORT", "50000") or "50000"))
    parser.add_argument("--dispatch", default=env("UDP_INGRESS_DISPATCH", "asterix,cot,nvg,json"),
                        help="protocols to also route to their own raw topic, comma-separated ({}); empty = plain dump".format(", ".join(sorted(DISPATCHERS))))
    parser.add_argument("--categories", default=env("ASTERIX_CATEGORIES", "all"), help="ASTERIX categories to publish, comma-separated, or 'all' (dispatcher asterix)")
    parser.add_argument("--multicast-group", default=env("UDP_INGRESS_MULTICAST_GROUP", ""))
    parser.add_argument("--multicast-interface", default=env("UDP_INGRESS_MULTICAST_INTERFACE", "0.0.0.0"))
    parser.add_argument("--allow-source", action="append", default=[env("UDP_INGRESS_ALLOW_SOURCE", "")],
                        help="allowed IPv4 address/CIDR; repeat or comma-separate")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.port <= 65_535:
        parser.error("--port must be between 1 and 65535")
    try:
        parse_categories(args.categories)
        parse_dispatchers(args.dispatch)
        if not parse_source_networks(args.allow_source) and os.environ.get("UDP_INGRESS_ALLOW_ANY") != "1":
            raise ValueError(
                "UDP_INGRESS_ALLOW_SOURCE is empty: the dump port would take data from anyone who can reach it. "
                "Set it to the sensor network (an address or CIDR, comma-separated), or set UDP_INGRESS_ALLOW_ANY=1 to accept every sender."
            )
    except ValueError as exc:
        parser.error(str(exc))
    run(args)


if __name__ == "__main__":
    main()
