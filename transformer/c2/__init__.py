"""c2: direct mode's connections to the C2 systems themselves (TAK Server, SitaWare HQ), with no Zenoh and no gateway in the path.

The engine publishes a decoded record through `publish_dual(session, topic, record, message, ...)` and `session.put(...)`; in direct mode the
"session" is a `Fanout` that hands each record to the C2 sinks (tak.TakSink, sitaware.NvgSink) instead of a router. How a marker looks is the
gateway's own layer code, copied unchanged (layers/vendors/tak/tak_layer.py, layers/vendors/sitaware/sitaware_layer.py); this package is the glue.

The topic a record gets from its route (`<root>/<domain>/<source>/<affiliation>/<entity>`) is kept: the layers choose the CoT type and the
SIDC from it with the same key patterns the gateway subscribes with, matched here by `key_matches` instead of by a router.

Echo guards (the gateway's rules): a record that came from TAK carries `_ingress: tak_server` and the TAK sink never sends it back; one from
SitaWare's NVG export carries `_ingress: sitaware_nvg` and the NVG sink never serves it back. Objects SitaWare exports with a `urn:efdi:` uri
(what this system served it) are dropped by protocols/vendors/sitaware/nvg.py, and CoT this system sent that TAK Server reflects back
(detail/efdi role fabric-export) is dropped by protocols/vendors/tak/cot.py.
"""

from __future__ import annotations

import json
import time

from protocols.vendors.random.track_generation import stamp
from protocols.vendors.random.track_views import about


def key_matches(pattern: str, key: str) -> bool:
    """Zenoh key-expression matching for the layers' patterns: `*` is one segment, `**` zero or more."""
    want, have = pattern.strip("/").split("/"), key.strip("/").split("/")

    def match(i: int, j: int) -> bool:
        if i == len(want):
            return j == len(have)
        if want[i] == "**":
            return match(i + 1, j) or (j < len(have) and match(i, j + 1))
        return j < len(have) and want[i] in ("*", have[j]) and match(i + 1, j + 1)

    return match(0, 0)


def first_match(patterns, key: str):
    """The first pattern (in the layer's own order) that matches the key, else None."""
    return next((pattern for pattern in patterns if key_matches(pattern, key)), None)


class Merged:
    """track_merge.py for direct mode (--merge): what the gateway's fusion service and its output layers do together, in one process."""

    def __init__(self) -> None:
        from translator.fusion.track_merge import About, HeldBack, Settings, TrackMerge
        self.about, self.merge, self.held = About, TrackMerge(Settings.from_env()), HeldBack()

    def one(self, topic: str, record: dict) -> dict:
        """The record as it is drawn (with its names, at the combined position), or its delete when another track already shows this object."""
        now = time.time()
        report = self.merge.report(record, self.about(**about(topic)), now)
        for uid in report.hold:
            self.held.hold(uid, self.merge.detail(uid), now)
        for uid, detail in report.release:
            self.held.release(uid, detail)
        track = report.track
        if track.get("_delete"):
            return track
        if self.held.is_suppressed(track, now):
            return {**track, "_delete": True}        # it may have been drawn before the hold began: take that marker away
        also = self.held.also_reported_by(track, now)
        return {**track, "also_reported_by": also, **(self.held.fused_position(track, now) or {})} if also else track


class Fanout:
    """What the engine publishes on in direct mode: every record goes to every sink, as a copy (a sink may add fields). `ingress` stamps
    where the records of this source came from (`tak_server` for TAK Server's stream), so the sink of that same C2 system leaves them out.
    `merge` (a Merged, the same one for every source) draws one marker for one object."""

    def __init__(self, sinks: list, root: str, ingress: str | None = None, verbose: bool = False, merge: "Merged | None" = None) -> None:
        self.sinks, self.root, self.ingress, self.verbose, self.merge = list(sinks), root.strip("/"), ingress, verbose, merge

    def deliver(self, topic: str, record: dict) -> None:
        relative = topic[len(self.root) + 1:] if topic.startswith(self.root + "/") else topic
        if self.ingress:
            record = dict(record, _ingress=self.ingress)
        if self.merge:
            record = self.merge.one(relative, record)
        for sink in self.sinks:
            try:
                sink.offer(relative, dict(record))
            except Exception as exc:  # noqa: BLE001 — one sink's trouble must not stop the others
                print("{} sink error on {}: {}".format(sink.name, record.get("uid", "?"), exc), flush=True)

    def put(self, topic: str, payload: bytes, encoding=None) -> None:
        """The engine's bare-JSON output (`json_semantic`): the same record, as JSON bytes."""
        try:
            record = json.loads(payload)
        except (TypeError, ValueError):
            return
        if isinstance(record, dict):
            self.deliver(topic, record)


def publish_dual(session: Fanout, topic: str, record: dict, message=None, **_views) -> None:
    """The engine's `publish_dual` in direct mode: no views to build, the record goes to the sinks. Stamped like the gateway's: a radar track gets the
    identity of its radar and number, else every move would be a new marker."""
    session.deliver(topic, stamp(record))


def no_subscribe(*_args, **_kwargs):
    raise RuntimeError("direct mode has no Zenoh: a check that needs a subscription cannot run here")


IO = {"subscribe": no_subscribe, "publish_dual": publish_dual, "payload_bytes": bytes}


def without_raw_views(route: dict) -> dict:
    """A copy of the route with no raw (native) view on any output: direct mode has no fabric to put a raw view on."""
    route = json.loads(json.dumps(route))
    for spec in (route.get("outputs") or {}).values():
        if isinstance(spec, dict):
            spec.pop("native", None)
    return route
