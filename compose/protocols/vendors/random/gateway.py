"""The Zenoh backend: the only module that imports zenoh directly.

Every protocol translator (ASTERIX, SAPIENT, STANAG, MQTT-JSON,
the `random/` bridges) and every fabric-facing bridge produces and consumes
plain dicts/bytes; opening a Zenoh session, publishing the JSON/SAPIENT/
protobuf views, and subscribing to a topic all go through here instead. That
keeps the transport swappable in one place — replacing Zenoh later means
editing this module, not every protocol file that uses it — and it doubles
as the shared onboarding layer bridges sit behind, since bridges are
per-user/per-integration code while getting data into and out of the fabric
is not.
"""

from __future__ import annotations

import json
import os
import time

import zenoh
from zenoh_auth import apply_zenoh_auth

import protocols as _protocols_pkg
from namespace_prefix import topic_root
from protocols.vendors.random.data_stats import record_in, record_missed  # noqa: F401  (re-exported: control/gateway.py star-imports this module)

# Re-exported so a category that needs to catch a connect-failure can do
# `from protocols.vendors.random.gateway import ZError` instead of importing zenoh itself.
ZError = zenoh.ZError

ORG = os.environ.get("PARTNER_NAMESPACE", "")
TOPIC_ROOT = topic_root()
# Anchored off protocols/__init__.py, not this file's own __file__ — this
# module has already moved once (protocols/gateway.py -> here) and a
# __file__-relative default silently breaks on the next move. Always
# overridden by EFDI_CERT_DIR in every real launch (start.sh/run.sh both
# export it unconditionally); this only matters for an ad-hoc/interactive
# run, where it should still resolve to this file's original home
# (compose/protocols/), not wherever it happens to live today.
HERE = os.path.dirname(os.path.abspath(_protocols_pkg.__file__))
CERT_DIR = os.environ.get("EFDI_CERT_DIR", HERE)
ENDPOINT = os.environ.get("ZENOH_LOCAL_ENDPOINT", "tcp/127.0.0.1:7448")


def make_config(endpoint: str | None = None, *, local: bool = True) -> "zenoh.Config":
    """Build a connect config for `endpoint` (default: this process's own
    standard endpoint). `local=False` skips EFDI's own mTLS auth/cert
    material entirely — for a relay bridge's upstream leg, which connects to
    a different (possibly partner-operated, possibly unauthenticated) router
    that EFDI's own certs don't apply to. Never skip auth for EFDI's own
    endpoint; this flag exists for that one relay case, not as a shortcut."""
    config = zenoh.Config()
    config.insert_json5("mode", '"client"')
    ep = endpoint or ENDPOINT
    config.insert_json5("connect/endpoints", json.dumps([ep]))
    if local:
        apply_zenoh_auth(config)
        if ep.startswith("tls"):
            config.insert_json5("transport/link/tls", json.dumps({
                # EFDI's own file names by default; a partner with its own CA and certificate names the three files (ZENOH_TLS_CA/CERT/KEY).
                "root_ca_certificate": os.environ.get("ZENOH_TLS_CA") or os.path.join(CERT_DIR, "efdi-ca-root.pem"),
                "connect_certificate": os.environ.get("ZENOH_TLS_CERT") or os.path.join(CERT_DIR, ORG + "-cert.pem"),
                "connect_private_key": os.environ.get("ZENOH_TLS_KEY") or os.path.join(CERT_DIR, ORG + "-key.pem"),
                "enable_mtls": True,
                "verify_name_on_connect": True,
            }))
    return config


def open_session(endpoint: str | None = None, *, local: bool = True):
    """Open a Zenoh session. See make_config() for `endpoint`/`local`."""
    return zenoh.open(make_config(endpoint, local=local))


def subscribe(session, topic: str, callback, *, history=None, recovery=None):
    """Declare a subscriber. The only place session.declare_subscriber() /
    zenoh.ext.declare_advanced_subscriber() is called directly.

    Plain by default (unchanged for every existing caller). Pass `history`
    (a zenoh.ext.HistoryConfig) and/or `recovery` (a zenoh.ext.RecoveryConfig)
    to opt a caller into reconnect catch-up / mid-session gap-healing —
    needed for a subscriber whose data must not silently go missing across a
    restart (see layers/vendors/tak/tak_layer.py). Not made the default for every caller
    here: replaying stale samples after reconnect is wrong for a command
    subscriber, where an old command must never fire again just because the process restarted."""
    if history is None and recovery is None and "/raw/" in topic and os.environ.get("EFDI_RECOVER_RAW", "1") != "0":
        # Raw data from edge routers that buffer (EDGE_BUFFER_SAMPLES on the edge): after a gap in the link, ask the publisher's cache for what
        # was missed. On by default (EFDI_RECOVER_RAW=0 turns it off); only raw topics; a start also replays up to EFDI_RECOVER_RAW_MAX_AGE_S seconds of cached samples.
        import zenoh.ext
        history = zenoh.ext.HistoryConfig(detect_late_publishers=True, max_age=float(os.environ.get("EFDI_RECOVER_RAW_MAX_AGE_S", "120")))
        recovery = zenoh.ext.RecoveryConfig(heartbeat=True)
    if history is not None or recovery is not None:
        import zenoh.ext
        sub = zenoh.ext.declare_advanced_subscriber(
            session, topic, callback,
            history=history, recovery=recovery, subscriber_detection=True,
        )
        _count_misses(sub, topic)
        return sub
    return session.declare_subscriber(topic, callback)


_MISS_LISTENERS: list = []     # a listener undeclares itself when dropped: keep each one as long as the process lives


def _miss_key(topic: str) -> str:
    """A file-name-safe stats key for a subscription: the topic with its separators and wildcards replaced, at most 120 characters."""
    return "".join(c if c.isalnum() or c in "-." else "_" for c in topic)[:120] or "topic"


def _count_misses(sub, topic: str) -> None:
    """Count the samples this subscription knows it lost (the publisher numbers its samples; a gap that recovery could not fill is a loss).
    Best effort: a Zenoh build without the listener only loses the counter."""
    key = _miss_key(topic)
    try:
        _MISS_LISTENERS.append(sub.sample_miss_listener(lambda miss: record_missed(key, miss.nb)))
    except Exception as exc:  # noqa: BLE001
        print("missed-sample counter not available for {}: {}".format(topic, exc), flush=True)


def payload_bytes(sample) -> bytes:
    payload = getattr(sample, "payload", sample)
    if hasattr(payload, "to_bytes"):
        return payload.to_bytes()
    return bytes(payload)


def payload_json(sample) -> object:
    return json.loads(payload_bytes(sample).decode("utf-8"))


def put_json(publisher, record: dict) -> None:
    publisher.put(json.dumps(record, separators=(",", ":"), ensure_ascii=False).encode(),
                  encoding=zenoh.Encoding.APPLICATION_JSON)


def base_record(source: str, uid: str, **fields) -> dict:
    record = {"_ts": time.time(), "_src": source, "uid": uid}
    record.update(fields)
    return record


def publish_dual(session, topic: str, track: dict, message_class, wrapper_field: str = "track", json_only: bool = False) -> None:
    """Publish one track on its object key, in every view (JSON/SAPIENT/protobuf).

    Thin wrapper over protocols.track_views.publish_dual that injects the
    zenoh module so callers never need their own `import zenoh`."""
    from protocols.vendors.random.track_views import publish_dual as _publish_dual
    _publish_dual(session, topic, track, message_class, zenoh, wrapper_field=wrapper_field, json_only=json_only)


def publish_collection(session, topic: str, track: dict, message_class, wrapper_field: str = "track") -> None:
    """Publish one track onto a stable, registry-friendly collection key.

    Thin wrapper over protocols.track_views.publish_collection — see its
    docstring for when to use this instead of publish_dual()."""
    from protocols.vendors.random.track_views import publish_collection as _publish_collection
    _publish_collection(session, topic, track, message_class, zenoh, wrapper_field=wrapper_field)


def publish_native(session, topic: str, payload: bytes, protocol: str,
                    profile: str = "", content_type: str = "application/octet-stream",
                    received_timestamp: float = 0.0) -> None:
    """Publish source bytes verbatim inside a RawEnvelope protobuf.

    Thin wrapper over protocols.track_views.publish_native — see its
    docstring for why this view exists alongside publish_dual()."""
    from protocols.vendors.random.track_views import publish_native as _publish_native
    _publish_native(session, topic, payload, protocol, zenoh, profile=profile,
                     content_type=content_type, received_timestamp=received_timestamp)
