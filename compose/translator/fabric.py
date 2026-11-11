"""fabric.py: what translator/engine.py needs from this repo's Zenoh layer, in one place. This is the only translator file that differs between
repos: here (an edge router) it re-exports the gateway helpers; the checks a route can name are translator/checks.py (duplicate checks off unless the
operator sets TRANSLATOR_CHECKS)."""

from __future__ import annotations

import time

from protocols.vendors.random.gateway import TOPIC_ROOT, open_session, payload_bytes, publish_dual, publish_native, subscribe  # noqa: F401
from protocols.vendors.random.track_views import add_version, dual_topic, native_topic, publish_sapient, semantic_topic  # noqa: F401
from translator.checks import is_own_force_track, make_stages, make_transforms  # noqa: F401


def connect(name: str):
    """A session, retried until the router is up."""
    while True:
        try:
            return open_session()
        except Exception as exc:  # noqa: BLE001
            print("{} Zenoh connect failed: {} — retry in 10s".format(name, exc), flush=True)
            time.sleep(10)
