#!/usr/bin/env python3
"""direct.py: the transformer straight to the C2 systems, TAK Server and SitaWare HQ, with no Zenoh and no router in the path.

    direct.py [ROUTE@SOURCE ...] --to tak,sitaware [--from tak,sitaware] [--merge] [-v]

ROUTE@SOURCE runs a route from a socket: a source the route itself names (`sapient@tcp_listen`, `cat48@udp_listen`, configured by that
route's own variables), or, for any route, `tcp_listen:PORT` / `udp_listen:PORT` (`generic_json@udp_listen:5500`), bound to DIRECT_BIND
(default 127.0.0.1) and taking only the peers in DIRECT_ALLOW_PEERS (addresses or CIDR networks; default loopback only). A route without
@SOURCE uses the socket source its variables configure. Such a generic source has `message` framing unless the route has its own: one
datagram (or one read from a TCP connection) is one message, so send JSON over UDP or one message per connection.

--to names where every decoded record goes: `tak` (CoT to TAK Server) and/or `sitaware` (the NVG 2.0 feed SitaWare pulls).
--from adds the C2 systems as sources: `tak` (TAK Server's stream, through the `cot` route) and/or `sitaware` (SitaWare's NVG export,
through the `nvg` route), so SitaWare -> TAK and TAK markers -> SitaWare work without anything else. A record never goes back to the C2 system
it came from. TAK users (devices with a position) do NOT reach SitaWare in direct mode: SitaWare takes force tracking over NFFI/FFI, which direct
mode does not have. --merge draws one marker for one object: two radars that see the same target, and radar with ADS-B by ICAO address or squawk
(fusion/track_merge.py). The settings (environment) are listed in README.md, "Direct to TAK and SitaWare".

Zenoh is never imported: the engine's sources and outputs are given a `c2.Fanout` in place of a session, and translator/fabric.py loads
Zenoh only when a Zenoh helper is asked for.
"""

from __future__ import annotations

import argparse
import os
import signal
import threading

from translator import engine
from translator.c2 import IO, Fanout, Merged, without_raw_views

ROOT = "direct"                                  # the topics are only used inside this process, to choose the CoT type and the SIDC
GENERIC_SOURCES = ("tcp_listen", "udp_listen")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


def _true(name: str, default: str = "") -> bool:
    return _env(name, default).lower() in {"1", "true", "yes", "on"}


def _hosts(port: int, *names: str) -> list[tuple[str, int]]:
    hosts = [_env(name) for name in names]
    return [(host, port) for host in hosts if host] or [("127.0.0.1", port)]


def _tak_tls(tls: bool, ca: str) -> None:
    if tls and not ca:
        raise SystemExit("TAK_CA is required when TAK TLS is on")


def make_sinks(names: list[str], verbose: bool) -> list:
    sinks = []
    for name in names:
        if name == "tak":
            from translator.c2.tak import TakSink
            port, tls = int(_env("TAK_PORT", "8089")), _true("TAK_TLS", "1")
            _tak_tls(tls, _env("TAK_CA"))
            if not tls:
                print("WARNING: sending CoT to TAK Server over plain TCP. Use TAK_TLS=1 with a client certificate on the streaming port (8089).",
                      flush=True)
            sinks.append(TakSink(_hosts(port, "TAK_HOST", "TAK_HOST_FALLBACK"), tls=tls, cert=_env("TAK_CERT") or None,
                                 key=_env("TAK_KEY") or None, ca=_env("TAK_CA") or None, server_name=_env("TAK_TLS_SERVER_NAME") or None,
                                 verbose=verbose))
        elif name == "sitaware":
            from translator.c2.sitaware import NvgSink
            sinks.append(NvgSink(bind=_env("SITAWARE_HQ_NVG_BIND", "127.0.0.1"), port=int(_env("SITAWARE_HQ_NVG_PORT", "8088")),
                                 path=_env("SITAWARE_HQ_NVG_PATH", "/nvg"), user=_env("SITAWARE_HQ_NVG_USER"),
                                 password=os.environ.get("SITAWARE_HQ_NVG_PASS", ""), allow_anonymous=_true("SITAWARE_HQ_NVG_ALLOW_ANONYMOUS"),
                                 allow_insecure_http=_true("SITAWARE_HQ_NVG_ALLOW_INSECURE_HTTP"), tls_cert=_env("SITAWARE_HQ_NVG_TLS_CERT"),
                                 tls_key=_env("SITAWARE_HQ_NVG_TLS_KEY"), stale_s=float(_env("SITAWARE_HQ_NVG_STALE_S", "120")),
                                 max_tracks=int(_env("SITAWARE_HQ_NVG_MAX_TRACKS", "10000")), verbose=verbose))
        else:
            raise SystemExit("--to takes tak and/or sitaware, not {!r}".format(name))
    return sinks


def socket_route(routes: dict, item: str) -> tuple[str, dict, str]:
    """(name, route, source kind) for one ROUTE[@SOURCE] argument."""
    name, _, kind = item.partition("@")
    if name not in routes:
        raise SystemExit("no route named {}".format(name))
    route = without_raw_views(routes[name])
    base, _, port = kind.partition(":")
    if port:
        if base not in GENERIC_SOURCES or not port.isdigit():
            raise SystemExit("{}: a generic source is tcp_listen:PORT or udp_listen:PORT".format(item))
        route.setdefault("sources", {})[base] = {"port": int(port), "bind": "127.0.0.1", "bind_env": "DIRECT_BIND", "allow_env": "DIRECT_ALLOW_PEERS"}
        return name, route, base
    kind = kind or engine.source_kind(route)
    if kind not in route.get("sources", {}):
        raise SystemExit("{}: no socket source {} (direct mode has no Zenoh): name one, e.g. {}@udp_listen:PORT".format(
            name, "configured" if kind == "zenoh" else "named " + kind, name))
    return name, route, kind


def run(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Routes and C2 systems straight to TAK Server and SitaWare HQ, no Zenoh")
    parser.add_argument("routes", nargs="*", metavar="ROUTE@SOURCE")
    parser.add_argument("--to", required=True, help="tak,sitaware: where the records go")
    parser.add_argument("--from", dest="sources", default="", help="tak,sitaware: the C2 systems that are sources too")
    parser.add_argument("--merge", action="store_true", help="one marker for one object seen by several sources")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args(argv)
    sink_names = [name.strip() for name in args.to.split(",") if name.strip()]
    c2_sources = [name.strip() for name in args.sources.split(",") if name.strip()]
    if not args.routes and not c2_sources:
        raise SystemExit("name at least one ROUTE@SOURCE or --from tak/sitaware")
    for name in c2_sources:
        if name not in ("tak", "sitaware"):
            raise SystemExit("--from takes tak and/or sitaware, not {!r}".format(name))

    routes = engine.load_routes()
    planned = [socket_route(routes, item) for item in args.routes]      # refuse a bad argument before anything is opened
    if "sitaware" in c2_sources and not _env("SITAWARE_NVG_EXPORT_URL_FILE"):
        raise SystemExit("--from sitaware needs SITAWARE_NVG_EXPORT_URL_FILE (a file holding the export URL, chmod 600)")
    sinks = make_sinks(sink_names, args.verbose)
    merge = Merged() if args.merge else None                            # one for all sources: that is what it compares
    workers = []
    for name, route, kind in planned:
        try:
            source = engine.TcpSource(Fanout(sinks, ROOT, verbose=args.verbose, merge=merge), name, route, ROOT, IO, kind)
            source.open()
            workers.append(source.run)
        except (ValueError, KeyError, OSError) as exc:                  # refused options or a port in use do not stop the others
            print("{}: not started: {}".format(name, exc), flush=True)
    if "tak" in c2_sources:
        from translator.c2.tak import TakSource
        port = int(_env("TAK_INGEST_PORT") or _env("TAK_PORT", "8089"))
        tls = _true("TAK_INGEST_TLS", _env("TAK_TLS", "1"))
        ca = _env("TAK_INGEST_CA") or _env("TAK_CA")
        _tak_tls(tls, ca)
        workers.append(TakSource(without_raw_views(routes["cot"]), ROOT, Fanout(sinks, ROOT, ingress="tak_server", verbose=args.verbose, merge=merge), IO,
                                 _hosts(port, "TAK_INGEST_HOST", "TAK_HOST", "TAK_HOST_FALLBACK"), tls=tls,
                                 cert=_env("TAK_INGEST_CERT") or _env("TAK_CERT") or None, key=_env("TAK_INGEST_KEY") or _env("TAK_KEY") or None,
                                 ca=ca or None, server_name=_env("TAK_TLS_SERVER_NAME") or None,
                                 reconnect_s=float(_env("TAK_COT_RECONNECT_S", "10"))).run)
    if "sitaware" in c2_sources:
        from translator.c2.sitaware import NvgExportSource, read_export_url
        path = _env("SITAWARE_NVG_EXPORT_URL_FILE")
        workers.append(NvgExportSource(without_raw_views(routes["nvg"]), ROOT, Fanout(sinks, ROOT, verbose=args.verbose, merge=merge), IO,
                                       read_export_url(path), name=_env("SITAWARE_NVG_NAME", "sitaware"),
                                       poll_s=float(_env("SITAWARE_NVG_POLL_S", "10")), republish_s=float(_env("SITAWARE_NVG_REPUBLISH_S", "60")),
                                       ca_file=_env("SITAWARE_NVG_CA_FILE") or None, allow_http=_true("SITAWARE_NVG_ALLOW_INSECURE_HTTP"),
                                       verbose=args.verbose).run)
    if not workers:
        raise SystemExit("no source started")

    stop = threading.Event()
    for work in workers:
        engine.worker(work, type(getattr(work, "__self__", work)).__name__)

    def on_signal(signum, _frame):
        print("shutting down on {}".format(signal.Signals(signum).name), flush=True)
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        try:
            signal.signal(sig, on_signal)
        except (OSError, ValueError):
            pass
    print("direct mode running: {} source(s) -> {}".format(len(workers), ", ".join(sink_names)), flush=True)
    stop.wait()
    for sink in sinks:
        sink.close()


if __name__ == "__main__":
    run()
