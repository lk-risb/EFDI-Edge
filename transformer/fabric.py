"""fabric.py: what engine.py needs from the Zenoh layer, in one place. The same file in every repository that carries the transformer: it
re-exports the Zenoh helpers, and the checks a route can name come from the module named by TRANSLATOR_CHECKS_MODULE (default checks.py, whose
duplicate checks stay off unless the operator sets TRANSLATOR_CHECKS). A deployment with track fusion (the EFDI gateway) names its own module
there instead of changing this file.

Zenoh itself is imported only when a Zenoh helper (open_session, payload_bytes, publish_dual, publish_native, subscribe) is asked for. The rest
(the topic root, the key helpers, the checks and transforms) needs no Zenoh, so direct mode (direct.py: sockets and C2 systems, no fabric) can
build a route's checks through the engine without loading it."""

from __future__ import annotations

import importlib
import os
import time

from namespace_prefix import topic_root
from protocols.vendors.random.track_views import add_version, dual_topic, native_topic, publish_sapient, semantic_topic  # noqa: F401

_checks = importlib.import_module(os.environ.get("TRANSLATOR_CHECKS_MODULE") or "translator.checks")   # needs make_stages, make_transforms, is_own_force_track
make_stages, make_transforms, is_own_force_track = _checks.make_stages, _checks.make_transforms, _checks.is_own_force_track

TOPIC_ROOT = topic_root()                       # the same call protocols/vendors/random/gateway.py makes for its own TOPIC_ROOT
_ZENOH_HELPERS = frozenset({"open_session", "payload_bytes", "publish_dual", "publish_native", "subscribe"})


def __getattr__(name: str):
    """The Zenoh helpers of protocols/vendors/random/gateway.py, imported on first use (`from translator.fabric import subscribe` lands here)."""
    if name in _ZENOH_HELPERS:
        from protocols.vendors.random import gateway
        return getattr(gateway, name)
    raise AttributeError("module {!r} has no attribute {!r}".format(__name__, name))


def connect(name: str):
    """A session, retried until the router is up."""
    from protocols.vendors.random.gateway import open_session
    while True:
        try:
            return open_session()
        except Exception as exc:  # noqa: BLE001
            print("{} Zenoh connect failed: {} — retry in 10s".format(name, exc), flush=True)
            time.sleep(10)
