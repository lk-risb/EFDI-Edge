"""Direct mode and SitaWare HQ, both ways, with no Zenoh.

Out (`NvgSink`): the NVG 2.0 feed that SitaWare PULLS (an "NVG Import Subscription" in HQ). Every record becomes an NVG item through the gateway's
own layer (layers/vendors/sitaware/sitaware_layer.py, unchanged: `NVGFeedCache`, `track_to_nvg_item`, the SIDC table); the HTTP server and its
rules are those of the gateway's `sitaware_bridge.py --direction out` (that file imports Zenoh, so it is not copied): loopback by default, Basic
auth unless anonymous is asked for, a non-loopback plain-HTTP feed refused unless the operator says it is an isolated lab, optional TLS,
`/healthz`, no Zenoh, fusion, feed lease, release rules or edge documents. A record that came from SitaWare (`_ingress: sitaware_nvg`) is never
served back to it; nor are SitaWare's own force tracks read back over NFFI/FFI (`_src` nffi/ffi).

In (`NvgExportSource`): SitaWare HQ publishes chosen layers at an NVG 2.0 export URL. The URL is the only protection of that export, so it is
treated as a password: read from a private file (SITAWARE_NVG_EXPORT_URL_FILE), never printed, logged or put in an error (errors give the reason
and the host only). Each successful poll is a full snapshot and goes through the `nvg` route (protocols/vendors/sitaware/nvg.py, which drops
objects with a `urn:efdi:` uri: what this system served to SitaWare) via the engine; an object missing from the next successful snapshot is
retracted. A failed fetch or a document that does not parse is never taken as an empty snapshot.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import os
import ssl
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from layers.vendors.sitaware.sitaware_layer import (
    _ACCESS_LOG_INTERVAL_S, _TOPIC_SIDC, _TOPIC_STALE_S, NVGFeedCache, _left_out_of_nvg, _radar_markers, _resolve_sidc,
)
from protocols.vendors.sitaware import nvg
from translator import engine
from translator.c2 import first_match

MAX_EXPORT_BYTES = 20_000_000
HTTP_TIMEOUT_S = 30


# --- out: the NVG feed SitaWare pulls ---

def basic_authorized(header: str | None, username: str, password: str) -> bool:
    if not header or not username or not password:
        return False
    expected = "Basic " + base64.b64encode("{}:{}".format(username, password).encode("utf-8")).decode("ascii")
    return hmac.compare_digest(header, expected)


def check_feed_settings(bind: str, port: int, path: str, user: str, password: str, allow_anonymous: bool, allow_insecure_http: bool,
                        tls_cert: str, tls_key: str) -> None:
    """The gateway's refusals (sitaware_bridge._validate_args), with the same setting names."""
    if not path.startswith("/") or "?" in path or "#" in path:
        raise SystemExit("SITAWARE_HQ_NVG_PATH must be an absolute path without query/fragment")
    if not (0 <= port <= 65535):
        raise SystemExit("SITAWARE_HQ_NVG_PORT must be between 1 and 65535")
    if bool(tls_cert) != bool(tls_key):
        raise SystemExit("Set both SITAWARE_HQ_NVG_TLS_CERT and SITAWARE_HQ_NVG_TLS_KEY")
    if not allow_anonymous and (not user or not password):
        raise SystemExit("Set SITAWARE_HQ_NVG_USER and SITAWARE_HQ_NVG_PASS, or explicitly set SITAWARE_HQ_NVG_ALLOW_ANONYMOUS=1")
    if bind not in {"127.0.0.1", "::1", "localhost"} and not tls_cert and not allow_insecure_http:
        raise SystemExit("Refusing a non-loopback plain-HTTP feed. Configure TLS, or explicitly set "
                         "SITAWARE_HQ_NVG_ALLOW_INSECURE_HTTP=1 for an isolated lab network.")


class NvgFeedServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, cache: NVGFeedCache, feed_path: str, username: str, password: str, allow_anonymous: bool, verbose: bool) -> None:
        self.cache, self.feed_path, self.username, self.password = cache, feed_path, username, password
        self.allow_anonymous, self.verbose = allow_anonymous, verbose
        self._lock = threading.Lock()
        self._counts = {"successful": 0, "unauthorized": 0}
        self._last = {"successful": None, "unauthorized": None}
        self._last_log = {"successful": 0.0, "unauthorized": 0.0}
        super().__init__(address, NvgFeedHandler)

    def record_feed_request(self, authorized: bool) -> bool:
        """Count one feed request; True when it should be logged (the first, then once a minute)."""
        outcome = "successful" if authorized else "unauthorized"
        now = time.monotonic()
        with self._lock:
            self._counts[outcome] += 1
            self._last[outcome] = time.time()
            if self._counts[outcome] == 1 or now - self._last_log[outcome] >= _ACCESS_LOG_INTERVAL_S:
                self._last_log[outcome] = now
                return True
        return False

    def request_stats(self) -> dict:
        def stamp(value):
            return None if value is None else datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        with self._lock:
            return {"successful_requests": self._counts["successful"], "unauthorized_requests": self._counts["unauthorized"],
                    "last_successful_request": stamp(self._last["successful"]), "last_unauthorized_request": stamp(self._last["unauthorized"])}


class NvgFeedHandler(BaseHTTPRequestHandler):
    server: NvgFeedServer
    timeout = 30                                     # a client that says nothing is dropped
    server_version = "NVG/1.0"
    sys_version = ""

    def _send(self, status: int, content_type: str, body: bytes, include_body: bool, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if include_body:
            self.wfile.write(body)

    def _route(self, include_body: bool) -> None:
        path = urllib.parse.urlsplit(self.path).path
        if path not in {self.server.feed_path, "/healthz"}:
            return self._send(404, "text/plain; charset=utf-8", b"Not found\n", include_body)
        if not (self.server.allow_anonymous or basic_authorized(self.headers.get("Authorization"), self.server.username, self.server.password)):
            if path == self.server.feed_path and self.server.record_feed_request(False):
                print("NVG feed rejected unauthorized request from {}".format(self.client_address[0]), flush=True)
            return self._send(401, "text/plain; charset=utf-8", b"Authentication required\n", include_body,
                              {"WWW-Authenticate": 'Basic realm="NVG feed", charset="UTF-8"'})
        if path == "/healthz":
            _, count = self.server.cache.document()
            body = json.dumps({"status": "ok", "tracks": count, "feed_requests": self.server.request_stats()}, separators=(",", ":")).encode()
            return self._send(200, "application/json; charset=utf-8", body, include_body)
        body, count = self.server.cache.document()
        if self.server.record_feed_request(True):
            print("NVG feed served {} tracks to {}".format(count, self.client_address[0]), flush=True)
        self._send(200, "application/xml; charset=utf-8", body, include_body, {"ETag": '"' + hashlib.sha256(body).hexdigest() + '"'})

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        self._route(include_body=True)

    def do_HEAD(self) -> None:  # noqa: N802
        self._route(include_body=False)

    def do_POST(self) -> None:  # noqa: N802
        self._send(405, "text/plain; charset=utf-8", b"Method not allowed\n", True, {"Allow": "GET, HEAD"})

    def log_message(self, fmt: str, *args) -> None:
        if self.server.verbose:
            print("NVG HTTP {} - {}".format(self.client_address[0], fmt % args), flush=True)


class NvgSink:
    """Records -> NVG items -> the feed SitaWare pulls."""

    name = "sitaware"

    def __init__(self, bind: str = "127.0.0.1", port: int = 8088, path: str = "/nvg", user: str = "", password: str = "",
                 allow_anonymous: bool = False, allow_insecure_http: bool = False, tls_cert: str = "", tls_key: str = "",
                 stale_s: float = 120.0, max_tracks: int = 10000, verbose: bool = False) -> None:
        check_feed_settings(bind, port, path, user, password, allow_anonymous, allow_insecure_http, tls_cert, tls_key)
        self.stale_s, self.verbose = stale_s, verbose
        self.cache = NVGFeedCache(stale_s, max_tracks)
        self.server = NvgFeedServer((bind, port), self.cache, path, user, password, allow_anonymous, verbose)
        scheme = "http"
        if tls_cert:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(tls_cert, tls_key)
            # The handshake runs in each client's own thread (its first read), under the handler's timeout: here it would run in the accept loop,
            # and one silent client would stop the feed for everyone.
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True, do_handshake_on_connect=False)
            scheme = "https"
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.5}, name="nvg-feed", daemon=True).start()
        print("SitaWare NVG feed listening on {}://{}:{}{} (stale={}s, max={})".format(scheme, bind, self.port, path, stale_s, max_tracks), flush=True)
        if scheme == "http" and user:
            print("WARNING: Basic Auth over plain HTTP. Use only on an isolated lab network; configure TLS otherwise.", flush=True)

    def offer(self, topic: str, track: dict) -> None:
        if track.get("_ingress") == "sitaware_nvg":
            return                                   # came from SitaWare: never served back to it
        if track.get("_src") in ("nffi", "ffi"):
            return                                   # SitaWare's own force tracks read back over NFFI/FFI
        if track.get("_delete"):
            self.cache.remove(track)
            return
        if _left_out_of_nvg(track):
            self.cache.remove(track)
            return
        if track.get("sensor_type") == "radar" and track.get("sac") is not None:
            track = _radar_markers.update(track)    # beam timing for the feed
            if track.get("msg_type") not in (None, "north_marker"):
                return
        pattern = first_match(_TOPIC_SIDC, topic)
        if pattern is None:
            return                                   # no SIDC for this kind of object: the gateway would not serve it either
        item_stale_s = max(self.stale_s, _TOPIC_STALE_S.get(pattern, self.stale_s))
        try:                                         # a publisher may ask for longer for what it re-sends rarely
            wanted = float(track.get("stale_s"))
            if math.isfinite(wanted) and 1 <= wanted <= 3600:
                item_stale_s = wanted
        except (TypeError, ValueError):
            pass
        uid = self.cache.upsert(track, _resolve_sidc(_TOPIC_SIDC[pattern], track), stale_s=item_stale_s)
        if self.verbose and uid:
            print("NVG feed cached {}".format(uid), flush=True)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# --- in: SitaWare's NVG export ---

def read_export_url(path: str) -> str:
    """The export URL from its private file (owner-only: it is a password). Errors never contain the URL."""
    try:
        mode = os.stat(path).st_mode
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise SystemExit("SITAWARE_NVG_EXPORT_URL_FILE must be readable by its owner only (chmod 600)")
        with open(path, encoding="utf-8") as handle:
            url = handle.read().strip()
    except OSError as exc:
        raise SystemExit("SITAWARE_NVG_EXPORT_URL_FILE could not be read: {}".format(type(exc).__name__)) from None
    if not url:
        raise SystemExit("SITAWARE_NVG_EXPORT_URL_FILE is empty")
    return url


def export_host(url: str) -> str:
    return urllib.parse.urlsplit(url).hostname or "?"


def fetch(url: str, ca_file: str | None = None, allow_http: bool = False) -> bytes:
    """GET the export, as the gateway's sitaware_nvg_bridge.fetch does. Errors name the reason, never the address. The server certificate is
    always verified (against `ca_file` when SitaWare's CA is not in the system store); there is no switch to turn that off."""
    if not (url.startswith("https://") or (allow_http and url.startswith("http://"))):
        raise RuntimeError("the URL must use https://")
    try:
        context = ssl.create_default_context(cafile=ca_file or None)
    except (OSError, ssl.SSLError):
        raise RuntimeError("the CA file could not be read") from None
    request = urllib.request.Request(url, headers={"Accept": "application/xml, text/xml"})
    try:
        with urllib.request.urlopen(request, context=context, timeout=HTTP_TIMEOUT_S) as response:
            body = response.read(MAX_EXPORT_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise RuntimeError("HTTP {}".format(exc.code)) from None
    except urllib.error.URLError as exc:
        raise RuntimeError("connection failed: {}".format(type(exc.reason).__name__)) from None
    except (OSError, ValueError) as exc:
        raise RuntimeError("request failed: {}".format(type(exc).__name__)) from None
    if len(body) > MAX_EXPORT_BYTES:
        raise RuntimeError("export larger than 20 MB")
    return body


def _fingerprint(record: dict) -> str:
    return json.dumps({key: value for key, value in record.items() if key != "_ts"}, sort_keys=True, default=str)


class NvgExportSource:
    """SitaWare's NVG export -> the `nvg` route -> the sinks. An unchanged object is sent again every `republish_s`, a vanished one is retracted."""

    def __init__(self, route: dict, root: str, fanout, io: dict, url: str, name: str = "sitaware", poll_s: float = 10.0,
                 republish_s: float = 60.0, ca_file: str | None = None, allow_http: bool = False,
                 verbose: bool = False) -> None:
        self.route, self.root, self.fanout, self.io = route, root, fanout, io
        self._url, self.name, self.host = url, name, export_host(url)
        self.poll_s, self.republish_s = max(2.0, poll_s), max(5.0, republish_s)
        self.ca_file, self.allow_http, self.verbose = ca_file, allow_http, verbose
        self.stages, _ = engine.make_stages(route.get("stages", []), root, fanout, io["subscribe"])
        self.transforms = engine.make_transforms(route.get("transforms", []), root, fanout)
        self.sent: dict[str, tuple[str, float, str]] = {}     # uid -> (fingerprint, sent at, topic)

    def __repr__(self) -> str:                                # never the URL
        return "NvgExportSource({}, host={})".format(self.name, self.host)

    def poll_once(self) -> dict:
        """One poll; the status line (never the URL). Nothing is retracted unless the export was read and parsed."""
        started = time.time()
        try:
            body = fetch(self._url, self.ca_file, self.allow_http)
            nvg.parse_nvg(body, "check")                      # raises when it is not readable NVG: a failed read, not an empty map
        except Exception as exc:  # noqa: BLE001
            return {"name": self.name, "host": self.host, "ok": False,
                    "error": str(exc) if isinstance(exc, RuntimeError) else "not a readable NVG document ({})".format(type(exc).__name__)}
        present, sent_now = set(), 0
        for topic, record, spec in engine.process(self.route, self.name, body, self.root, self.stages, nvg, specs=True, transforms=self.transforms):
            uid = str(record.get("uid"))
            present.add(uid)
            fingerprint = _fingerprint(record)
            previous = self.sent.get(uid)
            if previous is None or previous[0] != fingerprint or started - previous[1] >= self.republish_s:
                engine.publish(self.fanout, topic, record, spec, None, self.io["publish_dual"])
                self.sent[uid] = (fingerprint, started, topic)
                sent_now += 1
        gone = [uid for uid in self.sent if uid not in present]
        for uid in gone:
            _, _, topic = self.sent.pop(uid)
            self.fanout.deliver(topic, {"uid": uid, "_delete": True, "_ts": started, "_src": nvg.SOURCE_PREFIX + self.name,
                                        "_ingress": nvg.INGRESS_TAG})
        return {"name": self.name, "host": self.host, "ok": True, "objects": len(present), "sent": sent_now, "retracted": len(gone)}

    def run(self) -> None:
        print("SitaWare NVG export: polling {} ({}) every {}s".format(self.name, self.host, self.poll_s), flush=True)
        while True:
            try:
                status = self.poll_once()
            except Exception as exc:  # noqa: BLE001 — one object that cannot be handled must not end the import for good
                status = {"ok": False, "error": "{} while handling the export".format(type(exc).__name__)}
            if not status["ok"]:
                print("SitaWare NVG export {} ({}): {}".format(self.name, self.host, status["error"]), flush=True)
            elif self.verbose or status["sent"] or status["retracted"]:
                print("SitaWare NVG export {}: {} objects, {} sent, {} retracted".format(
                    self.name, status["objects"], status["sent"], status["retracted"]), flush=True)
            time.sleep(self.poll_s)
