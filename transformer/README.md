# transformer

The EFDI data translation program: one pure module per protocol turns sensor and C2 formats into normalized tracks and back, and
`engine.py` does all the input and output (Zenoh keys, TCP, UDP). This folder is the same, byte for byte, in every repository that
carries it (the transformer repository, EFDI-Gateway, EFDI-Edge and EFDI-Allies), so what the gateway runs is what partners get.

```text
engine.py, main.py   routes (.route.json files beside each protocol), sources, framing, publishing; main.py [route ...] runs them
checks.py            the checks and transforms a route can name (duplicate checks, radar and sensor privacy)
fabric.py            what the engine needs from Zenoh; the checks come from TRANSLATOR_CHECKS_MODULE (default checks.py)
direct.py, c2/       direct mode: routes straight to TAK Server and SitaWare HQ, no Zenoh
translator.py        the import name: `from translator import engine` resolves to this folder
control/             namespace_prefix.py, zenoh_auth.py (the topic root and the Zenoh credentials)
protocols/vendors/   <vendor>/<protocol>.py and its .route.json; random/proto/*.proto the track schemas
layers/vendors/      how a track looks in TAK (CoT) and SitaWare (NVG)
tests/               the program's tests; tests/vectors/<route>/<case>.json with SOURCES.md
generated/           protobuf bindings, built on the first test run, not committed
```

Run with this folder, `control/` and `generated/` on `PYTHONPATH`: `python3 main.py generic_json` (a route name, optionally
`route@source`, for example `cat48@udp_listen`). Tests: `python3 -m pytest tests` from this folder (needs pytest, protobuf, grpcio-tools;
eclipse-zenoh for the Zenoh round trip). A deployment with track fusion names its own checks module in `TRANSLATOR_CHECKS_MODULE` (the
EFDI gateway: `protocols.vendors.random.fusion_checks`) instead of changing a file here. Change this folder in one repository, then copy it
to the others (EFDI-Gateway `tools/sync-shared.sh --apply`); `tools/check-shared.sh` there fails on any difference.
