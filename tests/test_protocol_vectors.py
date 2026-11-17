"""Golden vectors for the protocol modules: `tests/vectors/<route>/<case>.json` = {"input": text | "input_hex": hex, "origin": str, "expect": [{"record": {...}, "hints": {...}}]}.

A vector pins what a protocol's `decode()` returns for one input. `expect` lists the records in order and names only the keys that matter (a subset match, so
a new extra key does not break it); an empty list means "not a track". Volatile keys (`_ts`) are never compared. The route name selects the protocol module (the
route file beside it), so a new protocol gets its vectors by adding a folder here. Vectors are shared files: the same set must pass in EFDI-Gateway, EFDI-Edge and
EFDI-Allies, which is the conformance check that the three copies of a protocol behave the same. Imports only `translator.*`, `protocols.*` and the standard library.
"""
import importlib
import json
import os
import sys

import pytest

for _sub in ("compose", "compose/control", "compose/protocols", "compose/protocols/vendors/random", "compose/generated", "."):
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", _sub))

from translator import engine, fabric  # noqa: E402,F401  (fabric puts the protocol folders on the path)

VECTORS = os.path.join(os.path.dirname(__file__), "vectors")


def _routes_with_vectors():
    return sorted(d for d in os.listdir(VECTORS) if os.path.isdir(os.path.join(VECTORS, d))) if os.path.isdir(VECTORS) else []


def _cases():
    for route in _routes_with_vectors():
        folder = os.path.join(VECTORS, route)
        for name in sorted(os.listdir(folder)):
            if name.endswith(".json"):
                yield pytest.param(route, os.path.join(folder, name), id="{}/{}".format(route, name[:-5]))


def _data(vector):
    return bytes.fromhex(vector["input_hex"]) if "input_hex" in vector else vector["input"].encode("utf-8")


@pytest.mark.parametrize("route_name,path", list(_cases()))
def test_vector(route_name, path, monkeypatch):
    with open(path, encoding="utf-8") as handle:
        vector = json.load(handle)
    for name, value in vector.get("env", {}).items():       # a protocol whose options come from the environment (STANAG 4586 profile)
        monkeypatch.setenv(name, value)
    route = engine.load_routes()[route_name]
    protocol = importlib.import_module(route["protocol"])
    decoder = engine.new_decoder(route, protocol)       # a protocol that keeps per-stream state (ASTERIX, SAPIENT) has its own decoder object
    for earlier in vector.get("before_hex", []):               # frames the same decoder sees first (a SAPIENT registration carries the velocity units)
        decoder.decode(bytes.fromhex(earlier), vector.get("origin", "vector"))
    got = decoder.decode(_data(vector), vector.get("origin", "vector"))
    expect = vector["expect"]
    assert len(got) == len(expect), "{} record(s) decoded, vector expects {}".format(len(got), len(expect))
    for (record, hints), want in zip(got, expect):
        for key, value in want.get("record", {}).items():
            assert record.get(key) == value, "record[{!r}] = {!r}, vector expects {!r}".format(key, record.get(key), value)
        for key, value in want.get("hints", {}).items():
            assert hints.get(key) == value, "hints[{!r}] = {!r}, vector expects {!r}".format(key, hints.get(key), value)


def test_every_vector_names_a_known_route():
    routes = engine.load_routes()
    unknown = [r for r in _routes_with_vectors() if r not in routes]
    assert not unknown, "vector folders without a route: {}".format(unknown)


def test_every_route_has_a_vector():
    """A protocol with no vector has no pinned behaviour: adding a route means adding at least one vector for it."""
    missing = sorted(set(engine.load_routes()) - set(_routes_with_vectors()))
    assert not missing, "routes without a vector: {}".format(missing)
