#!/usr/bin/env python3
"""Data ports: every datagram that arrives on them goes into Zenoh unchanged, whatever it is.

This is the edge router's whole data path. Nothing here decodes a payload; the zenoh-gateway does that.

  <topic root>/raw/udp/ingress     every datagram, in a RawEnvelope (efdi.data.v2): the bytes, source address, time, sequence number.
                                   CoT, NVG, ASTERIX or anything else is here, with protocol "unknown" unless a dispatcher below claims it.

Optional dispatchers (UDP_INGRESS_DISPATCH, comma-separated; empty = plain dump) additionally publish a datagram the dispatcher
recognises, still unchanged, on a topic the gateway already consumes:

  asterix   when the whole datagram is consecutive ASTERIX data blocks whose lengths add up exactly, each block on
            <topic root>/raw/asterix/cat<category> (ASTERIX_CATEGORIES limits which; default all)

cot / nvg  label a CoT <event> or an NVG <nvg> document as such in the envelope's protocol field (the datagram itself is not parsed)

A new protocol is one more entry in DISPATCHERS. Where data comes from (one process, so the gateway gets one report):

  UDP_INGRESS_PORT   ports for sensors on the network, comma-separated ("none": no such port); UDP_INGRESS_BIND, UDP_INGRESS_ALLOW_SOURCE
  EDGE_LOCAL_PORTS   ports inside this machine, for a program that runs on it: udp:PORT listens on 127.0.0.1, aartos:PORT reads the
                     HTTP Server block of an AARTOS program there and publishes its samples on <topic root>/raw/aartos/<router>-<port>

The topic root is <namespace prefix>/<this router's namespace>, for example
XX/UNIT/SITE-A-EDGE. Same raw topics as bridges/vendors/random/udp_ingress_bridge.py in the parent EFDI repo, so the gateway
treats this router's data like any pod's.
"""

import argparse
import http.client
import ipaddress
import json
import os
import re
import selectors
import socket
import struct
import sys
import threading
import time

import zenoh

from bridges.vendors.aaronia.aartos_bridge import poll_sample, stream_samples
from namespace_prefix import topic_root
from protocols.gateway import open_session
from protocols.raw_envelope import FULL_NAME, RawEnvelope

MAX_DATAGRAM = 65_535
# EDGE_BUFFER_SAMPLES (default 5000): each data publisher keeps its last N samples in memory and numbers them, so a gateway whose link was cut can ask for
# what it missed once the link is back (the gateway side: EFDI_RECOVER_RAW, on by default there). The cache is RAM only: N samples per topic, so how long a
# cut it covers is N divided by the datagram rate (5000 at 50 datagrams/s is 100 s), and a restart of the pod empties it. 0 gives the plain publisher, where a
# datagram that cannot go out is dropped.
BUFFER_SAMPLES = int(os.environ.get("EDGE_BUFFER_SAMPLES", "5000") or 0)
# EDGE_BUFFER_MAX_DATAGRAM (default 4096): the cache counts samples, not bytes, so 5000 samples of 64 KiB would be 320 MB on a small router. A sample larger
# than this goes out on a plain publisher instead: it still reaches the gateway, it is just not kept for recovery. Worst case per topic: samples x this.
BUFFER_MAX_DATAGRAM = int(os.environ.get("EDGE_BUFFER_MAX_DATAGRAM", "4096") or 0)

# Sensor data stays on this machine until the gateway has approved this router: a certificate alone is not enough to send. The gateway commands only the
# routers on its list (it asks each for its status by itself), and edge_control.py writes edge-control.counter at each command of a gateway it accepts; a T2
# has a counter of its own, which does not count here. Until then datagrams are dropped and counted, not published. No setting opens this.
# A router installed on its own (EDGE_MODE=standalone) has no gateway to wait for.
STATE_DIR = os.environ.get("POD_STATE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "control", "state"))
ENROLLED_FILE = os.path.join(STATE_DIR, "edge-control.counter")


class EnrollGate:
    """Open once the gateway's first signed command has been accepted, shut again while edge-control.held is there (edge_control.set_held: the gateway
    removed this router). Looks at the files at most once a second."""

    def __init__(self, required: bool | None = None, path: str | None = None):
        if required is None:
            required = os.environ.get("EDGE_MODE") != "standalone"
        self.required, self.path, self.dropped, self._open, self._checked = required, path or ENROLLED_FILE, 0, not required, 0.0
        self.held, self._enrolled = os.path.join(os.path.dirname(self.path), "edge-control.held"), False

    def is_open(self, now: float | None = None) -> bool:
        if not self.required:
            return True
        now = time.time() if now is None else now
        if now - self._checked >= 1.0:
            self._checked = now
            try:
                self._enrolled = self._enrolled or int(open(self.path).read().strip() or 0) > 0
            except (OSError, ValueError):
                pass
            self._open = self._enrolled and not os.path.exists(self.held)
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
    except ValueError as exc:
        raise ValueError("not JSON") from exc
    return "", []


# name -> function(datagram, asterix categories) returning (profile, [(topic suffix, payload)]); more protocols go here.
DISPATCHERS = {"asterix": dispatch_asterix, "cot": _xml_labeller("event"), "nvg": _xml_labeller("nvg"), "json": dispatch_json}


# Where this machine's translator looks for what is only labelled here. On its own: all of these. In a stack with EDGE_TRANSLATE=1: CoT only, because
# the gateway reads raw/udp/ingress but makes no tracks from CoT.
TRANSLATOR_READS = {"cot": "raw/cot", "nvg": "raw/nvg", "json": "raw/ingest"}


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


def parse_ports(value: str) -> tuple[int, ...]:
    """"50000,50010" -> (50000, 50010); "none" -> ()."""
    if value.strip().lower() == "none":
        return ()
    ports = tuple(int(item) if item.strip().isdecimal() else 0 for item in value.split(","))
    if not all(1 <= port <= 65_535 for port in ports):
        raise ValueError("invalid port list {!r}: numbers from 1 to 65535, comma-separated, or none".format(value))
    return ports


def parse_local_ports(value: str) -> tuple[tuple[str, int], ...]:
    """"udp:50010,aartos:54664" -> (("udp", 50010), ("aartos", 54664))."""
    found = []
    for item in filter(None, (item.strip() for item in value.split(","))):
        kind, _, port = item.partition(":")
        if kind not in ("udp", "aartos"):
            raise ValueError("invalid inside port {!r}: write udp:PORT or aartos:PORT".format(item))
        found.append((kind, *parse_ports(port)))
        if len(found[-1]) != 2:
            raise ValueError("invalid inside port {!r}".format(item))
    return tuple(found)


def open_udp_socket(bind: str, port: int, multicast_group: str = "", multicast_interface: str = ""):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if sys.platform == "win32":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)      # without it Windows lets a second program take the port over
    elif multicast_group:                            # only for a shared group: with it, a second program on a port silently takes the data of the first
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((bind, port))
    except OSError:
        sock.close()
        raise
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


PULL_QUIET_S = float(os.environ.get("EDGE_PULL_QUIET_S") or 30)                                     # an AARTOS stream silent for so long is opened again, or replaced by asking for samples
LOOPBACK = (ipaddress.ip_network("127.0.0.0/8"),)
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


class Relay:
    """Publishes what comes in, through whichever port: the gate, the counters and the publishers. The AARTOS readers run in threads of their own, so it locks."""

    def __init__(self, session, root: str, dispatchers, categories, verbose: bool):
        self.session, self.root, self.dispatchers, self.categories, self.verbose = session, root, dispatchers, categories, verbose
        self.gate = EnrollGate()
        if os.environ.get("EDGE_MODE") == "standalone":
            self.translated_here = TRANSLATOR_READS if os.environ.get("EDGE_TRANSLATE") != "0" else {}
        else:
            self.translated_here = {"cot": TRANSLATOR_READS["cot"]} if os.environ.get("EDGE_TRANSLATE") == "1" else {}
        self.router_zid = _router_zid(session)
        self._lock = threading.Lock()
        self._sequence = 0
        self._streams = {}                           # (label, source ip) -> [messages, bytes]; published as JSON for the gateway's map
        self._publishers = {}                        # topic suffix -> publisher, created when first needed
        self._stats = session.declare_publisher("{}/_meta/streams".format(root), congestion_control=zenoh.CongestionControl.DROP)

    def _put(self, suffix: str, payload: bytes, encoding) -> None:
        if suffix not in self._publishers:           # DROP: a slow uplink must never block the receive loop
            self._publishers[suffix] = declare_publisher(self.session, "{}/{}".format(self.root, suffix), zenoh.CongestionControl.DROP)
        self._publishers[suffix].put(payload, encoding=encoding)

    def _admit(self) -> bool:
        if self.gate.is_open():
            return True
        self.gate.dropped += 1
        if self.gate.dropped == 1 or self.gate.dropped % 1000 == 0:
            print("not enrolled yet: dropped {} message(s) (the gateway has not approved this router)".format(self.gate.dropped), flush=True)
        return False

    def _count(self, label: str, source: str, size: int) -> None:
        if len(self._streams) < STREAMS_MAX or (label, source) in self._streams:
            counts = self._streams.setdefault((label, source), [0, 0])
            counts[0] += 1
            counts[1] += size

    def datagram(self, datagram: bytes, source_ip: str, source_port: int, port: int) -> None:
        with self._lock:
            if not self._admit():
                return
            self._sequence += 1
            protocol, profile, routed = "unknown", "", []
            for name in self.dispatchers:
                try:
                    profile, routed = DISPATCHERS[name](datagram, self.categories)
                except ValueError:
                    continue
                protocol = name
                break
            if self.verbose:
                print("UDP {} bytes from {}:{} protocol={}{}".format(
                    len(datagram), source_ip, source_port, protocol, " " + profile if profile else ""), flush=True)
            self._count(protocol, source_ip, len(datagram))
            envelope = envelope_for(datagram, source_ip, source_port, self._sequence, protocol, profile, time.time())
            self._put("raw/udp/ingress", envelope.SerializeToString(), zenoh.Encoding.APPLICATION_PROTOBUF.with_schema(FULL_NAME))
            if protocol in self.translated_here:
                routed = [("{}/{}-{}".format(self.translated_here[protocol], os.environ.get("PARTNER_NAMESPACE", "edge"), port), datagram)]
            for suffix, payload in routed:
                self._put(suffix, payload, zenoh.Encoding.APPLICATION_OCTET_STREAM)

    def sample(self, suffix: str, label: str, payload: bytes) -> None:
        """A message read from a program on this machine, unchanged."""
        with self._lock:
            if self._admit():
                self._count(label, "127.0.0.1", len(payload))
                self._put(suffix, payload, zenoh.Encoding.APPLICATION_OCTET_STREAM)

    def report(self, ports) -> None:
        with self._lock:
            report = {"router_zid": self.router_zid, "port": ports[0] if ports else None, "ports": sorted(ports), "at": time.time(),
                      "waiting_for_gateway": not self.gate.is_open(), "dropped_unenrolled": self.gate.dropped,
                      "streams": [{"label": label, "source": source, "datagrams": counts[0], "bytes": counts[1]}
                                  for (label, source), counts in sorted(self._streams.items())[:STREAMS_MAX]]}
            self._stats.put(json.dumps(report, separators=(",", ":")).encode(), encoding=zenoh.Encoding.APPLICATION_JSON)

    def close(self) -> None:
        with self._lock:
            for publisher in self._publishers.values():
                publisher.undeclare()
            self.session.close()


def read_aartos(relay: Relay, port: int, stop: threading.Event) -> None:
    """Read an AARTOS HTTP Server block on this machine for ever. Its /stream is used while it speaks; some systems open it and never send, those are asked for
    /sample instead."""
    suffix = "raw/aartos/{}-{}".format(os.environ.get("PARTNER_NAMESPACE", "edge"), port)      # the decoder names the drones after it: unique among routers
    streaming = True
    while not stop.is_set():
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=PULL_QUIET_S)
        heard = False
        try:
            if streaming:
                for sample in stream_samples(connection, "/stream"):
                    heard = True
                    relay.sample(suffix, "aartos", sample)
                    if stop.is_set():
                        return
            else:
                while not stop.is_set():
                    sample = poll_sample(connection)
                    if sample is not None:
                        relay.sample(suffix, "aartos", sample)
                    stop.wait(0.3)
        except TimeoutError:                                 # silence is no error: open it again at once
            if not heard:
                streaming = False
                print("AARTOS {}: the stream is silent, asking for samples instead".format(port), flush=True)
            continue
        except (OSError, http.client.HTTPException) as exc:
            print("AARTOS {}: {}; trying again in 10s".format(port, exc or type(exc).__name__), flush=True)
        finally:
            connection.close()
        stop.wait(10)


def run(args, stop: threading.Event | None = None) -> None:
    stop = stop or threading.Event()
    root = topic_root()
    if not root:
        raise SystemExit("topic root is empty: set PARTNER_NAMESPACE (and the namespace prefix) first")
    allowed_sources = parse_source_networks(args.allow_source)
    # (address to listen on, port, who may send)
    closed = [(args.bind, port, allowed_sources) for port in args.port] + [("127.0.0.1", port, LOOPBACK) for kind, port in args.local_ports if kind == "udp"]
    while True:
        try:
            session = open_session()
            break
        except Exception as exc:
            print("UDP ingress Zenoh connect failed: {} — retry in 10s".format(exc), flush=True)
            time.sleep(10)
    relay = Relay(session, root, parse_dispatchers(args.dispatch), parse_categories(args.categories), args.verbose)
    pulled = [port for kind, port in args.local_ports if kind == "aartos"]
    if BUFFER_SAMPLES:
        print("buffering the last {} samples per topic for a gateway that was cut off".format(BUFFER_SAMPLES), flush=True)
    if relay.gate.required:
        print("waiting for the gateway: data is dropped until the first signed command is accepted ({})".format(ENROLLED_FILE), flush=True)
    print("dispatchers: {}; ASTERIX categories: {}".format(args.dispatch or "none (plain dump)", args.categories), flush=True)
    for port in pulled:
        print("AARTOS on this machine, port {} -> {}/raw/aartos".format(port, root), flush=True)
        threading.Thread(target=read_aartos, args=(relay, port, stop), daemon=True).start()
    ready = selectors.DefaultSelector()
    last_report = 0.0
    try:
        while not stop.is_set():
            if time.time() - last_report >= STREAMS_REPORT_S:      # also while the ports are quiet, so the gateway sees the rate fall to zero
                last_report = time.time()
                for door in list(closed):                          # a port held by another program, or an address that is not up yet, is tried again
                    bind, port, sources = door
                    try:
                        multicast = (args.multicast_group, args.multicast_interface) if sources is not LOOPBACK else ()
                        ready.register(open_udp_socket(bind, port, *multicast), selectors.EVENT_READ, sources)
                    except OSError as exc:
                        print("UDP port {}:{} not open: {}".format(bind, port, exc), flush=True)
                        continue
                    closed.remove(door)
                    print("UDP port {}:{} -> {}/raw/udp/ingress; allowed senders: {}".format(
                        bind, port, root, ",".join(map(str, sources)) or "any"), flush=True)
                relay.report([key.fileobj.getsockname()[1] for key in ready.get_map().values()] + pulled)
            if not ready.get_map():                                # only AARTOS here: Windows refuses to wait for no port at all
                stop.wait(min(STREAMS_REPORT_S, 1))
                continue
            for key, _ in ready.select(timeout=min(STREAMS_REPORT_S, 1)):
                datagram, (source_ip, source_port) = key.fileobj.recvfrom(MAX_DATAGRAM)
                if source_allowed(source_ip, key.data):
                    relay.datagram(datagram, source_ip, source_port, key.fileobj.getsockname()[1])
                elif args.verbose:
                    print("UDP rejected source", source_ip, flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        for key in list(ready.get_map().values()):
            key.fileobj.close()
        relay.close()


def arguments(argv=None):
    env = os.environ.get
    parser = argparse.ArgumentParser(description="Data ports: relay everything that arrives into Zenoh, unchanged")
    parser.add_argument("--bind", default=env("UDP_INGRESS_BIND", "0.0.0.0"), help="local address to listen on; the router's LAN address keeps it off the WAN side")
    parser.add_argument("--port", default=env("UDP_INGRESS_PORT", "") or "50000", help="UDP ports for sensors on the network, comma-separated, or none")
    parser.add_argument("--local-ports", default=env("EDGE_LOCAL_PORTS", ""), help="ports inside this machine: udp:PORT or aartos:PORT, comma-separated")
    parser.add_argument("--dispatch", default=env("UDP_INGRESS_DISPATCH", "asterix,cot,nvg,json"),
                        help="protocols to also route to their own raw topic, comma-separated ({}); empty = plain dump".format(", ".join(sorted(DISPATCHERS))))
    parser.add_argument("--categories", default=env("ASTERIX_CATEGORIES", "all"), help="ASTERIX categories to publish, comma-separated, or 'all' (dispatcher asterix)")
    parser.add_argument("--multicast-group", default=env("UDP_INGRESS_MULTICAST_GROUP", ""))
    parser.add_argument("--multicast-interface", default=env("UDP_INGRESS_MULTICAST_INTERFACE", "0.0.0.0"))
    parser.add_argument("--allow-source", action="append", default=[env("UDP_INGRESS_ALLOW_SOURCE", "")],
                        help="allowed IPv4 address/CIDR; repeat or comma-separate")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args(argv)
    try:
        args.port, args.local_ports = parse_ports(args.port), parse_local_ports(args.local_ports)
        if not args.port and not args.local_ports:
            raise ValueError("no port to take data from: set UDP_INGRESS_PORT or EDGE_LOCAL_PORTS")
        parse_categories(args.categories)
        parse_dispatchers(args.dispatch)
        if args.port and not parse_source_networks(args.allow_source) and os.environ.get("UDP_INGRESS_ALLOW_ANY") != "1":
            raise ValueError(
                "UDP_INGRESS_ALLOW_SOURCE is empty: the dump port would take data from anyone who can reach it. "
                "Set it to the sensor network (an address or CIDR, comma-separated), or set UDP_INGRESS_ALLOW_ANY=1 to accept every sender."
            )
    except ValueError as exc:
        parser.error(str(exc))
    return args


def main() -> None:
    run(arguments())


if __name__ == "__main__":
    main()
