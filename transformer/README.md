# transformer

One pure module per protocol turns sensor and C2 formats into normalized tracks and back; `engine.py` does all the input and output (Zenoh keys, TCP, UDP).

```text
engine.py, main.py   routes (.route.json files beside each protocol), sources, framing, publishing; main.py [route ...] runs them
checks.py            the checks and transforms a route can name (duplicate checks, radar and sensor privacy)
fusion/              one marker per object: track_merge.py (the rules), correlate.py (positions)
fabric.py            what the engine needs from Zenoh; the checks come from TRANSLATOR_CHECKS_MODULE (default checks.py)
direct.py, c2/       direct mode: routes straight to TAK Server and SitaWare HQ, no Zenoh
translator.py        the import name: `from translator import engine` resolves to this folder
control/             namespace_prefix.py, zenoh_auth.py (the topic root and the Zenoh credentials)
protocols/vendors/   <vendor>/<protocol>.py and its .route.json; random/proto/*.proto the track schemas
layers/vendors/      how a track looks in TAK (CoT) and SitaWare (NVG)
tests/               the program's tests; tests/vectors/<route>/<case>.json with SOURCES.md
generated/           protobuf bindings, built on the first test run, not committed
```

## Direct to TAK and SitaWare

`python3 direct.py ROUTE@SOURCE ... --to tak,sitaware [--from tak,sitaware] [--merge]` works with no Zenoh and no router. TAK users (devices with a position) do not reach SitaWare this way: SitaWare takes force
tracking over NFFI/FFI, which direct mode does not have. Example, radar
plots in and TAK out: `TAK_HOST=tak.example.org TAK_CA=ca.pem TAK_CERT=cert.pem TAK_KEY=key.pem python3 direct.py cat48@udp_listen:50048 --to tak`

| Setting | Meaning | Default |
|---|---|---|
| `DIRECT_BIND`, `DIRECT_ALLOW_PEERS` | address a `ROUTE@tcp_listen:PORT` or `@udp_listen:PORT` source listens on, and who may send to it | `127.0.0.1`, this machine only |
| `TAK_HOST`, `TAK_HOST_FALLBACK`, `TAK_PORT` | TAK Server | `127.0.0.1`, none, `8089` |
| `TAK_TLS`, `TAK_CA`, `TAK_CERT`, `TAK_KEY`, `TAK_TLS_SERVER_NAME` | TLS to TAK Server, both ways; `TAK_CA` is required with TLS | on |
| `TAK_INGEST_*` | other values for reading from TAK (`HOST`, `PORT`, `TLS`, `CA`, `CERT`, `KEY`) | the ones above |
| `SITAWARE_HQ_NVG_BIND`, `_PORT`, `_PATH` | the NVG feed SitaWare pulls | `127.0.0.1`, `8088`, `/nvg` |
| `SITAWARE_HQ_NVG_USER`, `_PASS`, `_TLS_CERT`, `_TLS_KEY` | login and certificate of that feed | none: refused unless you allow it by name |
| `SITAWARE_NVG_EXPORT_URL_FILE`, `SITAWARE_NVG_CA_FILE` | SitaWare's NVG export for `--from sitaware`: the file holding its address (chmod 600, the address is a password) | none |
| `POD_STATE_DIR` | where radar positions and counters are kept | `~/.local/state/efdi-transformer` |

A source that fails (port in use, crash) stops the program or is named at start: run it under systemd or another supervisor.

## Run and test

Run with this folder, `control/` and `generated/` on `PYTHONPATH`: `python3 main.py generic_json` (a route name, optionally
`route@source`, for example `cat48@udp_listen`). Tests: `python3 -m pytest tests` from this folder (needs pytest, protobuf, grpcio-tools;
eclipse-zenoh for the Zenoh round trip). A deployment with checks of its own names their module in `TRANSLATOR_CHECKS_MODULE` instead of changing a file here.
