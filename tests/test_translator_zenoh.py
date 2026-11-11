"""A real Zenoh round trip of the translator (two sessions on localhost, no router): raw JSON in -> a track view out, through routes.json."""
import json
import os
import socket
import sys
import time

import pytest

for _sub in ("compose", "compose/control", "compose/protocols", "compose/protocols/vendors/random", "compose/generated", "compose/generated/protocols"):
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", _sub))

zenoh = pytest.importorskip("zenoh")


def _session(listen=None, connect=None):
    config = zenoh.Config()
    config.insert_json5("mode", '"peer"')
    config.insert_json5("scouting/multicast/enabled", "false")
    config.insert_json5("scouting/gossip/enabled", "false")
    if listen:
        config.insert_json5("listen/endpoints", json.dumps([listen]))
    if connect:
        config.insert_json5("connect/endpoints", json.dumps([connect]))
    return zenoh.open(config)


def test_raw_json_becomes_a_track_through_a_route():
    from translator import engine
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        endpoint = "tcp/127.0.0.1:{}".format(probe.getsockname()[1])
    try:
        translator_session = _session(listen=endpoint)
        other = _session(connect=endpoint)
    except Exception as exc:  # noqa: BLE001
        pytest.skip("no local Zenoh link: {}".format(exc))
    root, seen = "T/partner-ally", []
    try:
        watcher = other.declare_subscriber(root + "/**/tracks/v1", lambda s: seen.append(str(s.key_expr)))
        runner = engine.RouteRunner(translator_session, "generic_json", engine.load_routes()["generic_json"], root, engine.zenoh_io())
        time.sleep(1.0)
        other.put(root + "/raw/ingest/ally/x/json", json.dumps({"id": "a1", "lat": 54.7, "lon": 25.3, "type": "drone"}).encode())
        deadline = time.time() + 10
        while not seen and time.time() < deadline:
            time.sleep(0.1)
        assert seen, "no track view arrived"
        assert all(key.startswith(root + "/") and "/ingest/" in key for key in seen)
        runner.close()
        watcher.undeclare()
    finally:
        other.close()
        translator_session.close()
