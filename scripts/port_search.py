#!/usr/bin/env python3
"""Which UDP ports on this machine carry data: listen for a while, name the format, propose the settings (data_ports.py asks before it writes any).

  sudo python3 port_search.py SECONDS        what arrived, as JSON (data_ports.py calls this; only the listening needs root)

Linux only: a packet socket sees a datagram before the firewall and without a program on the port. Windows and macOS need a driver or a tool for that, so
there the ports are named by the person. The format is named by the code that reads it: the relay (compose/bridges/recognise.py), then the transformer.
Standard library only.
"""
import base64
import collections
import functools
import importlib
import ipaddress
import json
import os
import socket
import struct
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOWEST = 1024                                        # below: DNS, DHCP, NTP, SNMP, syslog, HTTPS over UDP and the like
NEVER = {1900, 3478, 3702, 5349, 5353, 5355, 7446, 7447, 7448, 7449, 51820}      # SSDP, STUN, WS-Discovery, mDNS, LLMNR, the router itself, NetBird
READ_HERE = ("asterix", "cot", "nvg", "json")        # what the relay names and the router or the gateway reads from it
MAX_KEYS, MAX_SAMPLES, MAX_SAMPLE_BYTES, MAX_SENDERS = 512, 5, 4_000_000, 16
OTHERHOST, OUTGOING, BROADCAST = 3, 4, 1             # packet types of a packet socket


def datagram(kind: int, packet: bytes):
    """(port, source, destination, payload or None for a fragment) of an incoming IPv4 UDP packet that may be sensor data, else None."""
    if kind in (OTHERHOST, OUTGOING) or len(packet) < 20 or packet[0] >> 4 != 4:
        return None
    header = (packet[0] & 15) * 4
    total, flags = struct.unpack_from(">H2xH", packet, 2)
    if header < 20 or packet[9] != 17 or flags & 0x1FFF or total < header + 8 or len(packet) < header + 8:
        return None
    sport, dport, length = struct.unpack_from(">HHH", packet, header)
    if dport < LOWEST or dport in NEVER or sport in NEVER or 0 < sport < LOWEST:
        return None
    payload = None if flags & 0x2000 or length < 8 or len(packet) < header + length else packet[header + 8:header + length]
    return dport, socket.inet_ntoa(packet[12:16]), socket.inet_ntoa(packet[16:20]), payload


class Seen:
    """What arrived, in bounded memory."""

    def __init__(self):
        self.table, self.bytes = {}, 0

    def add(self, port: int, src: str, dst: str, payload, kind: str, iface: str = "") -> None:
        key = (port, src, dst)
        found = self.table.get(key)
        if found is None:
            if len(self.table) >= MAX_KEYS:          # a flood: what was seen once goes, a sensor sends again
                for old in [k for k, row in self.table.items() if row["count"] == 1]:
                    self.bytes -= sum(map(len, self.table.pop(old)["samples"]))
                if len(self.table) >= MAX_KEYS:      # shortcut: a flood that repeats every port can hide a sensor; listen again without it
                    return
            found = self.table[key] = {"port": port, "src": src, "dst": dst, "kind": kind, "iface": iface, "count": 0, "samples": []}
        found["count"] += 1
        if payload is not None and len(found["samples"]) < MAX_SAMPLES and self.bytes + len(payload) <= MAX_SAMPLE_BYTES:
            found["samples"].append(payload)
            self.bytes += len(payload)

    def rows(self) -> list:
        return list(self.table.values())


def drop_root() -> None:
    """Started with sudo: go back to the person before their data is parsed."""
    if sys.platform == "linux" and os.geteuid() == 0 and os.environ.get("SUDO_UID", "0") != "0":
        os.initgroups(os.environ["SUDO_USER"], int(os.environ["SUDO_GID"]))      # the docker group too: `change` restarts the router
        os.setgid(int(os.environ["SUDO_GID"]))
        os.setuid(int(os.environ["SUDO_UID"]))


def interfaces(sock) -> dict:
    """Name -> IPv4 address, and every multicast frame is let in: a sensor's group reaches the card only then."""
    import fcntl
    found = {}
    for index, name in socket.if_nameindex():
        try:
            sock.setsockopt(263, 1, struct.pack("iHH8s", index, 2, 0, b""))      # SOL_PACKET, PACKET_ADD_MEMBERSHIP, PACKET_MR_ALLMULTI
        except OSError:
            pass
        try:
            found[name] = socket.inet_ntoa(fcntl.ioctl(sock, 0x8915, struct.pack("256s", name.encode()[:15]))[20:24])      # SIOCGIFADDR
        except OSError:
            pass
    return found


def is_own(address: str, known: dict) -> bool:
    if address not in known:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            try:
                probe.bind((address, 0))
                own = True
            except OSError:
                own = False
        if len(known) >= MAX_KEYS:
            known.clear()
        known[address] = own
    return known[address]


def listen(seconds: float):
    """The rows of Seen, or None where this cannot be done."""
    if sys.platform != "linux":
        return None
    seen, known, end = Seen(), {}, time.monotonic() + seconds
    with socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(0x0800)) as sock:      # IPv4 that comes in, loopback once
        addresses = interfaces(sock)
        drop_root()
        while (left := end - time.monotonic()) > 0:
            sock.settimeout(left)
            try:
                packet, (name, _, kind, *_) = sock.recvfrom(65535)
            except TimeoutError:
                break
            found = datagram(kind, packet)
            if not found:
                continue
            port, src, dst, payload = found
            first = int(dst.split(".")[0])
            if first == 127:
                where = "local"
            elif 224 <= first <= 239:
                where = "multicast"
            elif kind == BROADCAST or dst == "255.255.255.255":
                where = "broadcast"
            elif is_own(dst, known):
                where = "network"
            else:
                continue                             # this machine only forwards it
            seen.add(port, src, dst, payload, where, addresses.get(name, ""))
    return seen.rows()


@functools.lru_cache(maxsize=None)
def _module(name: str):
    for extra in (str(ROOT / "transformer"), str(ROOT / "transformer" / "control"), str(ROOT / "compose" / "generated"), str(ROOT / "compose"),      # start.sh's order
                  *map(str, ROOT.glob("compose/venv/lib/python*/site-packages"))):
        if extra not in sys.path:
            sys.path.append(extra)
    try:
        return importlib.import_module(name)
    except Exception:                                # noqa: BLE001 - not installed yet, or for another Python: that format stays unnamed
        return None


@functools.lru_cache(maxsize=None)
def _decodable() -> set:
    routes = json.loads((ROOT / "transformer" / "protocols" / "vendors" / "asterix" / "cat.route.json").read_text(encoding="utf-8"))["routes"]
    return {int(route["name"].removeprefix("cat")) for route in routes}


def name(payload: bytes) -> str:
    """The format of one datagram, or "unknown"."""
    if not payload:
        return "unknown"
    relay = _module("bridges.recognise")
    for label, dispatch in (relay.DISPATCHERS if relay else {}).items():
        try:
            _, routed = dispatch(payload, None)
            if label == "asterix" and not {int(suffix.rsplit("cat", 1)[1]) for suffix, _ in routed} <= _decodable():
                continue
            if label == "json" and not _has_position(payload):      # any program may send JSON; a track has a position
                continue
        except Exception:                            # noqa: BLE001 - hostile bytes are just not this format
            continue
        return label
    for label, where in (("nffi", "nffi.nffi"), ("ffi", "nffi.ffi"), ("cap", "random.cap"), ("sapient", "sapient.flex335"),
                         ("tak_cot", "tak.cot_json"), ("stanag4609", "stanag.stanag")):
        module = _module("protocols.vendors." + where)
        route = {"options": {"variant": {"default": "4609"}}} if label == "stanag4609" else None
        try:
            if module and module.sniff(payload, "", route) is not None:
                return label
        except Exception:                            # noqa: BLE001
            continue
    return "unknown"


def _has_position(payload: bytes) -> bool:
    reader = _module("protocols.vendors.random.generic_json")
    if not reader:
        return False
    document = json.loads(payload)
    documents = document if isinstance(document, list) else [document]
    return any(reader.normalize(one, "") or reader.expand_batch(one) for one in documents[:20])


def numbers(setting: str) -> set:
    return {int(part.rpartition(":")[2]) for part in setting.split(",") if part.strip().rpartition(":")[2].isdecimal()}


def look(rows: list, seconds: float, ours: str = "", allow: str = "", free=lambda port: True):
    """(one line for each port, the settings for the ports that are chosen). `ours`: what the router takes already."""
    ports = collections.defaultdict(list)
    for row in rows:
        ports[row["port"]].append(row)
    allowed = [ipaddress.ip_network(item.strip(), strict=False) for item in allow.split(",") if item.strip()]
    found, chosen, inside, senders, group, settings = [], [], [], set(), None, {}
    for port, group_rows in sorted(ports.items()):
        kinds = {row["kind"] for row in group_rows}
        kind = next(k for k in ("multicast", "broadcast", "network", "local") if k in kinds)
        formats = collections.Counter(name(payload) for row in group_rows for payload in row["samples"])
        label = formats.most_common(1)[0][0] if formats else "unknown"
        sources = sorted({row["src"] for row in group_rows}, key=ipaddress.ip_address)
        here = all(row["src"].startswith("127.") or row["src"] == row["dst"] for row in group_rows)
        item = {"port": port, "kind": kind, "format": label, "pps": round(sum(row["count"] for row in group_rows) / seconds, 1),
                "from": "this machine" if here else ",".join(sources[:3]) + (" +{}".format(len(sources) - 3) if len(sources) > 3 else ""),
                "take": False, "why": ""}
        outside = [] if kind == "local" else [src for src in sources if allowed and not any(ipaddress.ip_address(src) in net for net in allowed)]
        if port in numbers(ours):
            item["why"] = "taken already"
        elif not free(port):
            if label == "unknown":
                continue                             # mostly the answers to programs of this machine
            item["why"] = "another program receives this port"
        elif label == "unknown":
            item["why"] = "unknown format"
        elif label not in READ_HERE:
            item["why"] = "nothing reads this from the relay: name the port yourself if your gateway does"
        elif kind == "local" and any(row["dst"] != "127.0.0.1" for row in group_rows):
            item["why"] = "the router listens on 127.0.0.1 only"
        elif len(sources) > MAX_SENDERS:
            item["why"] = "too many senders"
        elif kind == "multicast" and group not in (None, next(row["dst"] for row in group_rows if row["kind"] == kind)):
            item["why"] = "the router joins one multicast group"
        else:
            item["take"] = True
            if kind == "local":
                inside.append("udp:{}".format(port))
            else:
                chosen.append(str(port))
                senders.update(sources)
                if outside:
                    item["why"] = "{} not in the allowed senders: added".format(",".join(outside[:3]))
                if kind in ("multicast", "broadcast"):
                    settings["UDP_INGRESS_BIND"] = "0.0.0.0"      # a socket on one address gets neither; the allowed senders still hold
                    item["why"] = (item["why"] + "; " if item["why"] else "") + "{}: listens on every address".format(kind)
                if kind == "multicast":
                    first = next(row for row in group_rows if row["kind"] == kind)
                    group = first["dst"]
                    settings.update(UDP_INGRESS_MULTICAST_GROUP=group, UDP_INGRESS_MULTICAST_INTERFACE=first["iface"] or "0.0.0.0")
        found.append(item)
    if chosen:
        settings["UDP_INGRESS_PORT"] = ",".join(chosen)
        extra = [src + "/32" for src in sorted(senders, key=ipaddress.ip_address) if not any(ipaddress.ip_address(src) in net for net in allowed)]
        settings["UDP_INGRESS_ALLOW_SOURCE"] = ",".join([item.strip() for item in allow.split(",") if item.strip()] + extra)
    if inside:
        settings["EDGE_LOCAL_PORTS"] = ",".join(inside)
    return found, settings


def main() -> int:
    rows = listen(float(sys.argv[1]))
    for row in rows or ():
        row["samples"] = [base64.b64encode(sample).decode() for sample in row["samples"]]
    print(json.dumps(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
