"""The Zenoh backend: the only module that imports zenoh directly.

Every protocol translator (ASTERIX, SAPIENT, STANAG, Sparkplug, MQTT-JSON,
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

from namespace_prefix import topic_root
from protocols.data_stats import record_in

# Re-exported so a category that needs to catch a connect-failure can do
# `from protocols.gateway import ZError` instead of importing zenoh itself.
ZError = zenoh.ZError

ORG = os.environ.get("PARTNER_NAMESPACE", "")
TOPIC_ROOT = topic_root()
HERE = os.path.dirname(os.path.abspath(__file__))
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
    config.insert_json5("scouting/multicast/enabled", "false")      # the router is known: no search, no multicast port
    if local:
        apply_zenoh_auth(config)
        if ep.startswith("tls"):
            config.insert_json5("transport/link/tls", json.dumps({
                "root_ca_certificate": os.path.join(CERT_DIR, "efdi-ca-root.pem"),
                "connect_certificate": os.path.join(CERT_DIR, ORG + "-cert.pem"),
                "connect_private_key": os.path.join(CERT_DIR, ORG + "-key.pem"),
                "enable_mtls": True,
                "verify_name_on_connect": True,
            }))
    return config


def open_session(endpoint: str | None = None, *, local: bool = True):
    """Open a Zenoh session. See make_config() for `endpoint`/`local`."""
    return zenoh.open(make_config(endpoint, local=local))


def subscribe(session, topic: str, callback):
    """Declare a subscriber. The only place session.declare_subscriber() is called directly."""
    return session.declare_subscriber(topic, callback)


def payload_bytes(sample) -> bytes:
    payload = getattr(sample, "payload", sample)
    if hasattr(payload, "to_bytes"):
        return payload.to_bytes()
    return bytes(payload)








def publish_dual(session, topic: str, track: dict, message_class, wrapper_field: str = "track") -> None:
    """Publish one track on its object key, in every view (JSON/SAPIENT/protobuf).

    Thin wrapper over protocols.track_views.publish_dual that injects the
    zenoh module so callers never need their own `import zenoh`."""
    from protocols.track_views import publish_dual as _publish_dual
    _publish_dual(session, topic, track, message_class, zenoh, wrapper_field=wrapper_field)


def publish_collection(session, topic: str, track: dict, message_class, wrapper_field: str = "track") -> None:
    """Publish one track onto a stable, registry-friendly collection key.

    Thin wrapper over protocols.track_views.publish_collection — see its
    docstring for when to use this instead of publish_dual()."""
    from protocols.track_views import publish_collection as _publish_collection
    _publish_collection(session, topic, track, message_class, zenoh, wrapper_field=wrapper_field)


def publish_native(session, topic: str, payload: bytes, protocol: str,
                    profile: str = "", content_type: str = "application/octet-stream",
                    received_timestamp: float = 0.0) -> None:
    """Publish source bytes verbatim inside a RawEnvelope protobuf.

    Thin wrapper over protocols.track_views.publish_native — see its
    docstring for why this view exists alongside publish_dual()."""
    from protocols.track_views import publish_native as _publish_native
    _publish_native(session, topic, payload, protocol, zenoh, profile=profile,
                     content_type=content_type, received_timestamp=received_timestamp)
