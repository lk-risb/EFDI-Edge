"""Direct mode and TAK Server, both ways, with no Zenoh.

Out (`TakSink`): every record the routes decode becomes CoT through the gateway's own layer (layers/vendors/tak/tak_layer.py, unchanged) and goes
to TAK Server over the gateway's own writer (protocols/vendors/random/tak_transport.py: plain TCP, or TLS with a client certificate, one writer
thread, reconnect, bounded queue). What the gateway's `tak_bridge.py --direction out` does around the layer is repeated here, without its Zenoh
subscriptions, fusion, twin hold-back, feed lease, release rules and latency report (that file imports Zenoh, so it is not copied):
a delete (`_delete`) becomes a CoT delete (a drawing-tool type for a shape or trail), a trail goes when its marker has not been sent for
TAK_TRAIL_ORPHAN_S, a moving marker is dead-reckoned between reports, a radar site status becomes the site marker and its beam. The UID is
percent-encoded at the CoT output by tak_layer (WinTAK 5.8 breaks on an apostrophe). A record that came from TAK itself (`_ingress: tak_server`)
is never sent back. Raw CAT-48/CAT-20 tracks are NOT held back as the gateway does (it waits for its fusion to re-key them): direct mode has
no fusion, so holding them back would hide every radar track for good.

In (`TakSource`): a second connection to TAK Server's streaming port, as the gateway's `--direction in`. The bytes are cut into whole
<event> frames and decoded by the `cot` route (protocols/vendors/tak/cot.py) through the engine, so its checks run as on any source; every
record is stamped `_ingress: tak_server`. CoT this system sent that TAK reflects back is dropped by cot.py (detail/efdi role fabric-export).
"""

from __future__ import annotations

import os
import socket
import ssl
import threading
import time

from layers.vendors.tak import radar_marker
from layers.vendors.tak.tak_layer import (
    LAND_STALE_S, _DR_MIN_MS, _DR_TICK_S, _RADAR_COT_TYPE, _TOPIC_COT,
    _course, _delete_point_cot, _extrapolate_pos, _is_adsb_surface_vehicle, _is_ground_station,
    _radar_cot_type, _radar_status, _radar_status_lock, _speed_ms, _track_stale_s, _uid, shape_cots, track_to_cot,
)
from protocols.vendors.random.tak_transport import TcpSender, _enable_keepalive
from protocols.vendors.tak import cot
from translator import engine
from translator.c2 import first_match, key_matches

TRAIL_SUFFIX = "-TRAIL"
RADAR_STATUS_KEY = "land/*/radar/*/radar/**"                 # the gateway's radar status subscription, relative to the root


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


class TakSink:
    """Records -> CoT -> TAK Server."""

    name = "tak"

    def __init__(self, hosts: list[tuple[str, int]], tls: bool = False, cert: str | None = None, key: str | None = None,
                 ca: str | None = None, server_name: str | None = None, verbose: bool = False, sender=None) -> None:
        self.sender = sender or TcpSender(hosts, tls=tls, certfile=cert, keyfile=key, cafile=ca, server_name=server_name)
        self.verbose = verbose
        self.lock = threading.Lock()
        self.dr: dict[str, dict] = {}                # uid -> what dead reckoning needs
        self.drawn: set = set()                      # uids sent as drawing-tool shapes (u-d-f): their delete must name that type
        self.marker_seen: dict[str, float] = {}      # uid -> when a marker (not a trail) was last sent
        self.trail_sent: dict[str, float] = {}       # trail uid -> when it was last sent
        self.trail_orphan_s = _env_float("TAK_TRAIL_ORPHAN_S", 180.0)
        self.radar = radar_marker.RadarMarkers()
        self.civil_radars: set = set()
        self.beam_hz = _env_float("TAK_RADAR_BEAM_HZ", 5.0)
        self.radar_keepalive_s = _env_float("TAK_RADAR_KEEPALIVE_S", 60.0)
        self._radar_ticker = None
        threading.Thread(target=self._dr_loop, name="tak-dead-reckoning", daemon=True).start()

    # --- one record ---

    def offer(self, topic: str, track: dict) -> None:
        if track.get("_ingress") == "tak_server":
            return                                   # came from this TAK Server: never back into it
        if key_matches(RADAR_STATUS_KEY, topic):
            return self._radar_site(topic, track)
        if track.get("_delete"):
            return self._delete(track)
        pattern = first_match(_TOPIC_COT, topic)
        if pattern is None:
            return                                   # no layer entry for this kind of object: the gateway would not send it either
        cot_type_or_fn, stale_s = _TOPIC_COT[pattern]
        if _is_adsb_surface_vehicle(track):
            cot_type, stale_used = "a-n-G-E-V", LAND_STALE_S
        elif _is_ground_station(track):
            cot_type, stale_used = _RADAR_COT_TYPE, LAND_STALE_S
        else:
            cot_type = cot_type_or_fn(track) if callable(cot_type_or_fn) else cot_type_or_fn
            stale_used = _track_stale_s(track, stale_s)
        events = shape_cots(track, cot_type, stale_s=stale_used)
        if not events:
            return
        for xml in events:
            self.sender.send(xml)
        uid = _uid(track)
        now = time.time()
        with self.lock:
            if 'type="u-d-f"' in events[0][:400]:
                self.drawn.add(uid)
            if uid.endswith(TRAIL_SUFFIX):
                self.trail_sent[uid] = now
            else:
                self.marker_seen[uid] = now
            lat, lon = track.get("lat_deg"), track.get("lon_deg")
            if lat is not None and lon is not None and not track.get("_extrap") and track.get("_src") != "AARTOS":
                self.dr[uid] = {"track": track, "cot_type": cot_type, "stale_s": stale_used, "base_ts": float(track.get("_ts", now)),
                                "base_lat": lat, "base_lon": lon}
        if self.verbose:
            print("CoT {} uid={} src={}".format(cot_type, uid, track.get("_src", "?")), flush=True)

    def _delete(self, track: dict) -> None:
        uid = _uid(track)
        with self.lock:
            drawn = uid in self.drawn or uid.endswith(TRAIL_SUFFIX)
            self.drawn.discard(uid)
            self.dr.pop(uid, None)                   # or dead reckoning would send the deleted marker again
            self.marker_seen.pop(uid, None)
            trail = self.trail_sent.pop(uid + TRAIL_SUFFIX, None) is not None
            self.drawn.discard(uid + TRAIL_SUFFIX)
        self.sender.send(_delete_point_cot(uid, track.get("_ts"), "u-d-f" if drawn else "a-u-G"))
        if trail:                                    # the trail goes with its marker
            self.sender.send(_delete_point_cot(uid + TRAIL_SUFFIX, track.get("_ts"), "u-d-f"))
        if self.verbose:
            print("CoT deleted {}".format(uid), flush=True)

    def _radar_site(self, topic: str, track: dict) -> None:
        """A radar status: the site marker (only when the route's radar_privacy left it a position) and the beam, as the gateway draws them."""
        civil = "/radar/neutral/radar" in "/" + topic
        sac, sic = track.get("sac"), track.get("sic")
        track = self.radar.update(track)
        if sac is not None:
            key = "{}-{}".format(sac, sic if sic is not None else 0)
            with self.lock:
                (self.civil_radars.add if civil else self.civil_radars.discard)(key)
            if track.get("msg_type") in (None, "north_marker"):
                with _radar_status_lock:
                    _radar_status[key] = track
        if track.get("lat_deg") is None or track.get("lon_deg") is None:
            return                                   # the position is withheld: no marker, ring or beam
        if track.get("msg_type") not in (None, "north_marker"):
            return                                   # a sector crossing only re-synchronises the beam
        if self._radar_ticker is None:
            self._radar_ticker = threading.Thread(target=self._radar_loop, name="tak-radar-beam", daemon=True)
            self._radar_ticker.start()
        xml = track_to_cot(track, _radar_cot_type(track, civil), stale_s=LAND_STALE_S * 2)
        if xml:
            self.sender.send(xml)

    # --- on the sink's own clock ---

    def _radar_loop(self) -> None:
        period, last_keepalive = 1.0 / max(self.beam_hz, 0.1), 0.0
        while True:
            time.sleep(period)
            try:
                with self.lock:
                    civil = set(self.civil_radars)
                for status, azimuth, rotation in self.radar.beams():
                    beam = dict(status, sweep_azimuth_deg=azimuth, _ts=time.time())
                    beam["sensor_id"] = "BEAM-" + str(status.get("sensor_id", "RADAR"))
                    beam["sensor_name"] = (status.get("sensor_name") or "RADAR") + " BEAM"
                    xml = track_to_cot(beam, _radar_cot_type(status, radar_marker.radar_key(status) in civil), stale_s=max(rotation * 0.6, 1.0))
                    if xml:
                        self.sender.send(xml)
                if time.time() - last_keepalive >= 1.0:
                    last_keepalive = time.time()
                    for status in self.radar.due(self.radar_keepalive_s):
                        xml = track_to_cot(status, _radar_cot_type(status, radar_marker.radar_key(status) in civil), stale_s=LAND_STALE_S * 2)
                        if xml:
                            self.sender.send(xml)
            except Exception as exc:  # noqa: BLE001 — a display extra must never stop the sink
                print("radar beam/keepalive error: {}".format(exc), flush=True)

    def _dr_loop(self) -> None:
        while True:
            time.sleep(_DR_TICK_S)
            try:
                self._tick(time.time())
            except Exception as exc:  # noqa: BLE001
                print("dead reckoning error: {}".format(exc), flush=True)

    def _tick(self, now: float) -> None:
        """Retract the trail of a marker no longer sent, and dead-reckon the markers that have not reported since the last tick."""
        with self.lock:
            orphans = [uid for uid, sent in self.trail_sent.items()
                       if now - max(self.marker_seen.get(uid[:-len(TRAIL_SUFFIX)], 0.0),
                                    sent if uid[:-len(TRAIL_SUFFIX)] not in self.marker_seen else 0.0) > self.trail_orphan_s]
            for uid in orphans:
                self.trail_sent.pop(uid, None)
                self.drawn.discard(uid)
            for uid in [u for u, seen in self.marker_seen.items() if now - seen > 3600]:
                self.marker_seen.pop(uid, None)
            for uid in [u for u, state in self.dr.items() if now - state["base_ts"] > state["stale_s"]]:
                self.dr.pop(uid)                     # stale on the client: nothing left to move
            items = list(self.dr.items())
        for uid in orphans:
            self.sender.send(_delete_point_cot(uid, now, "u-d-f"))
        for uid, state in items:
            age = now - state["base_ts"]
            if age < _DR_TICK_S or age > state["stale_s"] * 0.85:
                continue
            speed = _speed_ms(state["track"])
            if speed < _DR_MIN_MS or state["base_lat"] is None or state["base_lon"] is None:
                continue
            lat, lon = _extrapolate_pos(state["base_lat"], state["base_lon"], speed, _course(state["track"]), age)
            xml = track_to_cot(dict(state["track"], lat_deg=lat, lon_deg=lon, _ts=now, _extrap=True), state["cot_type"], stale_s=_DR_TICK_S * 3)
            if xml:
                self.sender.send(xml)

    def close(self) -> None:
        self.sender.close()


# --- TAK Server -> records ---

class CotStream:
    """cot.py as a stream protocol: TAK Server sends events back to back on one connection, cot.py reads one event."""

    decode = staticmethod(cot.decode)
    split_frames = staticmethod(cot.split_frames)


def open_tak(host: str, port: int, tls: bool, cert: str | None, key: str | None, ca: str | None, server_name: str | None) -> socket.socket:
    """A connection to TAK Server for reading, set up as the gateway's tak_bridge does (keepalive, TLS with the server name checked)."""
    raw = socket.create_connection((host, port), timeout=30)
    _enable_keepalive(raw)
    if not tls:
        raw.settimeout(None)                         # TAK may be quiet for long: TCP keepalive finds a dead peer instead
        return raw
    context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=ca)
    context.check_hostname = True
    if cert and key:
        context.load_cert_chain(cert, key)
    secured = context.wrap_socket(raw, server_hostname=server_name or host)      # within the 30 s above: a server that never answers must not hold us
    secured.settimeout(None)
    return secured


class TakSource:
    """TAK Server's stream -> the `cot` route -> the sinks (stamped `_ingress: tak_server`)."""

    def __init__(self, route: dict, root: str, fanout, io: dict, hosts: list[tuple[str, int]], tls: bool = False, cert: str | None = None,
                 key: str | None = None, ca: str | None = None, server_name: str | None = None, reconnect_s: float = 10.0) -> None:
        route = dict(route, framing="stream", sources={"tak_server": {}})
        self.source = engine.TcpSource(fanout, route["name"], route, root, io, "tak_server")
        self.source.protocol = CotStream
        self.hosts, self.tls, self.cert, self.key, self.ca, self.server_name = hosts, tls, cert, key, ca, server_name
        self.reconnect_s = reconnect_s

    def run(self) -> None:
        index = 0
        while True:
            host, port = self.hosts[index % len(self.hosts)]
            sock = None
            try:
                sock = open_tak(host, port, self.tls, self.cert, self.key, self.ca, self.server_name)
                print("TAK in: {} connected to {}:{}".format("TLS" if self.tls else "TCP", host, port), flush=True)
                self.source.feed(sock, "tak", None)
            except (EOFError, OSError, ValueError) as exc:
                print("TAK in: {}:{} {} - retry in {}s".format(host, port, exc, self.reconnect_s), flush=True)
                index += 1
                time.sleep(self.reconnect_s)
            finally:
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
