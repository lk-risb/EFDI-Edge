"""engine.py: the Zenoh side of a protocol. A route (a `<protocol>.route.json` file beside the protocol: data, not code) says which key to read, which protocol module decodes it, where the
result goes and which checks run in between. The protocol module never sees a key, a root or a session.

Protocol blueprint (a folder under protocols/vendors/): the protocol file has `decode(data: bytes, origin: str) -> list[(record, hints)]`
(hints: what the record says about itself, e.g. domain, affiliation, entity, event) and, where it has an encoder, `encode(...)` in the same file;
a stream protocol also has `split_frames(buffer)` and may keep per-stream state in `new_decoder(options)` (whose object may carry `split_frames`
and `keepalive()` itself, so one file can hold several variants). Its `<protocol>.route.json` names the input key, optional sources (`tcp_connect`,
`tcp_listen`, `udp_listen`), the output key template(s), the checks and the protobuf message. Nothing here is edited to add a protocol. `process()` is pure (no Zenoh) so it can be tested; `run()` is the I/O. Everything this file needs from the fabric (session, publish, key helpers,
checks) comes from `translator/fabric.py`, the one file that differs between repos.
"""

from __future__ import annotations

import importlib
import json
import os
import time

from protocols.vendors.random import finite, identity

# protocols/ sits inside translator/ (EFDI-Allies, since 2026-11-19) or beside it (EFDI-Gateway and EFDI-Edge: compose/protocols).
_HERE = os.path.dirname(os.path.abspath(__file__))
PROTOCOLS_DIR = next((d for d in (os.path.join(_HERE, "protocols"), os.path.join(os.path.dirname(_HERE), "protocols")) if os.path.isdir(d)),
                     os.path.join(os.path.dirname(_HERE), "protocols"))


def _fill(value, variables: dict):
    """A defaults value with the route's own variables put in (`<N>` -> the route's vars["N"]), through dicts and lists."""
    if isinstance(value, str):
        for name, text in variables.items():
            value = value.replace("<{}>".format(name), str(text))
        return value
    if isinstance(value, dict):
        return {key: _fill(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [_fill(item, variables) for item in value]
    return value


def expand(document: dict) -> list[dict]:
    """The routes of one route file. A file is one route, or `{"defaults": {...}, "routes": [...]}` for a protocol with many alike (one per
    ASTERIX category): each route is the defaults with its own keys on top (a dict such as `options` is merged one level deep), and `<NAME>`
    in a defaults string is replaced by the route's `vars`."""
    if "routes" not in document:
        return [document]
    out = []
    for own in document["routes"]:
        route = _fill(document.get("defaults", {}), own.get("vars", {}))
        for key, value in own.items():
            if key == "vars":
                continue
            route[key] = dict(route[key], **value) if isinstance(value, dict) and isinstance(route.get(key), dict) else value
        out.append(route)
    return out


DISTRIBUTION = ("public", "controlled")


def load_routes(protocols_dir: str = PROTOCOLS_DIR, max_distribution: str | None = None) -> dict:
    """Every route found beside a protocol file: `protocols/vendors/<vendor>/<protocol>.route.json`. Adding a protocol is adding its folder (the
    protocol file with decode/encode, and its route file); nothing in translator/ is edited.

    A route may say `"distribution": "controlled"` (default `public`): a format whose specification is not public, kept in a private tree. With
    `max_distribution` (or `EFDI_MAX_DISTRIBUTION`) set to `public` such a route is not loaded, so a build meant for open release cannot pick one up by
    accident. Unset means everything found is loaded. An unknown value is an error, never a silent "load all"."""
    limit = max_distribution or os.environ.get("EFDI_MAX_DISTRIBUTION") or "controlled"
    if limit not in DISTRIBUTION:
        raise ValueError("EFDI_MAX_DISTRIBUTION must be public or controlled, not {!r}".format(limit))
    routes = {}
    for folder, _dirs, files in sorted(os.walk(protocols_dir)):
        for name in sorted(files):
            if name.endswith(".route.json"):
                with open(os.path.join(folder, name), encoding="utf-8") as handle:
                    document = json.load(handle)
                for route in expand(document):
                    rank = route.get("distribution", "public")
                    if rank not in DISTRIBUTION:
                        raise ValueError("route {}: distribution must be public or controlled, not {!r}".format(route["name"], rank))
                    if DISTRIBUTION.index(rank) > DISTRIBUTION.index(limit):
                        continue
                    if route["name"] in routes:
                        raise ValueError("two routes are named {}".format(route["name"]))
                    routes[route["name"]] = route
    return routes


def origin_of(route: dict, key: str, root: str) -> str:
    """What the protocol is told about where a sample came from: the whole key, the first segment after a prefix, or everything after it."""
    mode, after = route.get("origin", "key"), route.get("origin_after", "").format(root=root)
    if mode == "key" or not after:
        return key
    if not key.startswith(after):
        return key if mode == "segment" else ""
    rest = key[len(after):]
    return rest.split("/", 1)[0] if mode == "segment" else rest


def process(route: dict, key: str, data: bytes, root: str, stages: dict, protocol=None, specs: bool = False, transforms: dict | None = None) -> list:
    """(output topic without view suffix, record) for every record the protocol decodes from one sample, after the route's transforms and stages.
    With specs=True each item also carries its output spec (how to publish it): a route has one `output`, or `outputs` chosen by the record's
    hints["event"]. A transform (the pod's own policy, e.g. what it withholds) may change the record and its hints, or drop it by returning
    None. Two hints speak to the publisher: `native` (this record's own source bytes, for the raw view, when one message holds several records;
    None withholds the raw view) and `json_only` (publish the JSON view alone)."""
    protocol = protocol or importlib.import_module(route["protocol"])
    origin = origin_of(route, key, root)
    out = []
    for record, hints in protocol.decode(data, origin):
        if not finite.usable(record):
            continue
        record, hints = identity.normalize(record), dict(hints)
        for name in route.get("transforms", []):
            changed = (transforms or {})[name](record, hints)
            if changed is None:
                break
            record, hints = changed
        else:
            if any(stages[name](record) for name in route.get("stages", [])):
                continue                                     # a stage said drop
            hints.setdefault("entity", record.pop("_entity", "unit"))
            spec = route["outputs"][hints["event"]] if "outputs" in route else {"key": route["output"], "publish": "dual", "kind": route.get("kind")}
            record.pop("_kind", None)                        # what measured it is ours to say (track_merge.py), never the data's
            if spec.get("kind"):
                record["_kind"] = spec["kind"]
            if "native" in hints or hints.get("json_only"):
                spec = dict(spec, **({"_frame": hints.pop("native")} if "native" in hints else {}), **({"json_only": True} if hints.pop("json_only", False) else {}))
            topic = spec.get("key", "").format(root=root, **hints)
            out.append((topic, record, spec) if specs else (topic, record))
    return out


def make_transforms(names, root: str, session) -> dict:
    """The transforms a route names. Which exist is the repo's own (fabric.py): they are the pod's policy, never the protocol's."""
    if not names:
        return {}
    from translator import fabric
    return fabric.make_transforms(names, root, session)


def make_stages(names, root: str, session, subscribe) -> tuple[dict, list]:
    """The checks a route names (only those are built), and the subscriptions they hold open. Which checks exist is the repo's own (fabric.py)."""
    from translator import fabric
    return fabric.make_stages(names, root, session, subscribe)


def publish(session, topic: str, record: dict, spec: dict, message, publish_dual, frame: bytes = b"", reply=None) -> None:
    """One record out, the way its output spec says: every view (dual, optionally with the source bytes verbatim on the raw view), bare JSON on
    the key / on the full taxonomy key, or bytes back to the connection the data came from (reply)."""
    mode = spec.get("publish", "dual")
    if mode == "reply":
        if reply is not None:
            reply(record["bytes"])
        return
    if mode == "dual":
        if "message" in spec:                                # an output with its own message class (a status beside the tracks of one route)
            module, name = spec["message"].split(":")
            message = getattr(importlib.import_module(module), name)
        extra = {key: spec[option] for key, option in (("wrapper_field", "wrapper"), ("json_only", "json_only")) if option in spec}
        publish_dual(session, topic, record, message, **extra)
        native = spec.get("native")
        frame = spec.get("_frame", frame)                    # the record's own bytes when the protocol gave them; None withholds the raw view
        if native and frame:                                 # the original message, untouched, beside the views of the same object
            from translator.fabric import native_topic, publish_native, semantic_topic
            publish_native(session, native_topic(semantic_topic(topic, record)), frame, native["protocol"],
                           profile=native.get("profile", ""), content_type=native.get("content_type", ""))
        return
    if mode == "json_semantic":                              # .../{type}/{id}/tracks/v1, JSON only (a sensor-site marker)
        from translator.fabric import add_version, semantic_topic
        topic = add_version(semantic_topic(topic, record))
    session.put(topic, json.dumps(record).encode(), encoding=spec.get("encoding", "application/json"))


def options_of(route: dict) -> dict:
    """What the translator hands a protocol's decoder: the pod's namespace and the route's own options, read from the environment here so a
    protocol file never reads it."""
    out = {"namespace": os.environ.get("PARTNER_NAMESPACE", "")}
    for name, spec in route.get("options", {}).items():
        value = os.environ.get(spec.get("env", ""), "") or spec.get("default", "")
        if value:
            out[name] = value
    return out


def new_decoder(route: dict, protocol=None, source: str = "zenoh"):
    """The thing with `.decode(data, origin)`: the protocol's own decoder object when it keeps state per stream (`new_decoder(options)`), else the
    module. The option `source_kind` tells it what the data comes from (`zenoh`, or a socket source): only a Zenoh key has an access list in front."""
    protocol = protocol or importlib.import_module(route["protocol"])
    return protocol.new_decoder(dict(options_of(route), source_kind=source)) if hasattr(protocol, "new_decoder") else protocol


def frames_of(route: dict, protocol, buffer: bytearray, data: bytes, decoder=None, carry: bool = True) -> list[bytes]:
    """`message` framing (the default): one sample or datagram is one message. `stream` framing: bytes are appended to the buffer and
    `split_frames(buffer)` (the decoder's own when it has one, else the protocol module's) takes the complete messages off it. `blocks` framing:
    the same split, but a sample or datagram is a whole number of messages, so nothing is carried over to the next one (carry=False); only a
    byte stream (TCP) carries."""
    framing = route.get("framing")
    if framing not in ("stream", "blocks"):
        return [data]
    if framing == "blocks" and not carry:
        buffer = bytearray()
    buffer.extend(data)
    return (getattr(decoder, "split_frames", None) or protocol.split_frames)(buffer)


def message_class(route: dict):
    module, name = route["message"].split(":")
    return getattr(importlib.import_module(module), name)


class RouteRunner:
    """One route on a session, fed from its Zenoh key. Loaded at start and kept running; a crash is the supervisor's to restart. The checks keep
    their memory (ids already seen) for as long as the process lives."""

    def __init__(self, session, name: str, route: dict, root: str, io: dict) -> None:
        import threading
        self.session, self.name, self.route, self.root, self.io = session, name, route, root, io
        self.lock = threading.Lock()
        self.protocol = importlib.import_module(route["protocol"])
        self.decoder = new_decoder(route, self.protocol)
        self.message = message_class(route) if "message" in route else None
        self.buffers: dict = {}                              # key -> the unfinished bytes of that key's stream: a broken stream spoils only itself
        self.stages, self.stage_subs = make_stages(route.get("stages", []), root, session, io["subscribe"])
        self.transforms = make_transforms(route.get("transforms", []), root, session)
        self.topic_in = os.environ.get(route.get("input_env", "")) or route["input"].format(root=root)
        self.subscriber = io["subscribe"](session, self.topic_in, self.on_sample)
        print("{}: {}".format(name, self.topic_in), flush=True)

    def on_sample(self, sample) -> None:
        try:
            with self.lock:
                key = str(sample.key_expr)
                buffer = self.buffers.pop(key, None) or bytearray()
                self.buffers[key] = buffer                   # last used last; the oldest goes when there are too many
                if len(self.buffers) > 1024:
                    del self.buffers[next(iter(self.buffers))]
                for frame in frames_of(self.route, self.protocol, buffer, self.io["payload_bytes"](sample), self.decoder, carry=False):
                    try:
                        for topic, record, spec in process(self.route, key, frame, self.root, self.stages, self.decoder, specs=True, transforms=self.transforms):
                            publish(self.session, topic, record, spec, self.message, self.io["publish_dual"], frame=frame)
                    except Exception as exc:  # noqa: BLE001 — one bad block must not drop the blocks behind it
                        print("{} error on {}: {}: {}".format(self.name, key, type(exc).__name__, exc), flush=True)
        except Exception as exc:  # noqa: BLE001 — one bad message must not stop the stream
            print("{} error on {}: {}".format(self.name, sample.key_expr, exc), flush=True)

    def close(self) -> None:
        self.subscriber.undeclare()
        for sub in self.stage_subs:
            sub.undeclare()


def _peer_rule(rule: str) -> tuple[str, str]:
    """(name, address or network) of one allow-list entry: `192.0.2.10`, `192.0.2.0/24`, or with a name, `sensor-a=192.0.2.10`."""
    name, _, network = rule.rpartition("=")
    return name.strip(), network.strip()


def _peer_match(peer: str, rules: list[str]):
    """The first allow-list entry (name, network) that holds the address, else None."""
    import ipaddress
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return None
    for rule in rules:
        name, network = _peer_rule(rule)
        try:
            if address in ipaddress.ip_network(network, strict=False):
                return name, network
        except ValueError:
            continue
    return None


def peer_allowed(peer: str, rules: list[str]) -> bool:
    """A listener accepts loopback only, unless rules (addresses or CIDR networks, each optionally `name=`) are given."""
    if not rules:
        return peer in {"127.0.0.1", "::1"}
    return _peer_match(peer, rules) is not None


def peer_name(peer: str, rules: list[str]) -> str:
    """What the protocol is told a socket sample came from: the name of the allow-list entry that holds the address (`name=address`), else
    the address. A name keeps addresses out of the records and lets release rules and visibility lists name the sensor."""
    match = _peer_match(peer, rules)
    return match[0] if match and match[0] else peer


class TcpSource:
    """A route fed from a socket instead of a Zenoh key: `tcp_connect` dials a source and reconnects (and sends the decoder's `keepalive()` every
    `keepalive_s` seconds when the source spec asks for it), `tcp_listen` accepts sources that dial in (allowed peers only, each served in its
    own thread, at most MAX_PEERS at once) and may answer them (`reply` outputs), `udp_listen` takes datagrams (one datagram is one message).
    Bytes go through the same framing, decoder, stages and outputs as the Zenoh source. A peer's allow-list name, when it has one, is the
    origin the protocol sees (`peer_name`)."""

    RECONNECT_S = 5
    MAX_PEERS = 32                                           # sensors one listener serves at once; more are turned away

    def __init__(self, session, name: str, route: dict, root: str, io: dict, kind: str) -> None:
        import threading
        self.session, self.name, self.route, self.root, self.io, self.kind = session, name, route, root, io, kind
        self.spec = route["sources"][kind]
        self.protocol = importlib.import_module(route["protocol"])
        self.message = message_class(route) if "message" in route else None
        self.stages, self.stage_subs = make_stages(route.get("stages", []), root, session, io["subscribe"])
        self.transforms = make_transforms(route.get("transforms", []), root, session)
        self.timeout = float(os.environ.get(self.spec.get("timeout_env", ""), "") or self.spec.get("timeout", 60))
        self.lock = threading.Lock()                         # the stages and transforms are shared by every connection's thread
        self.peers, self.peers_lock = 0, threading.Lock()
        self.server = None                                   # the listening socket, once open() has it
        new_decoder(route, self.protocol)                    # a route whose options are refused fails here, at start, not on every connection

    def port(self) -> int:
        return int(os.environ.get(self.spec.get("port_env", ""), "") or self.spec.get("port", 0))

    def handle(self, decoder, buffer: bytearray, data: bytes, origin: str, reply) -> None:
        answers: list = []
        with self.lock:
            for frame in frames_of(self.route, self.protocol, buffer, data, decoder, carry=self.kind != "udp_listen"):
                try:
                    for topic, record, spec in process(self.route, origin, frame, self.root, self.stages, decoder, specs=True, transforms=self.transforms):
                        publish(self.session, topic, record, spec, self.message, self.io["publish_dual"], frame=frame, reply=answers.append if reply else None)
                except Exception as exc:  # noqa: BLE001 — one bad message must not end a sensor's connection or this thread
                    print("{} error from {}: {}: {}".format(self.name, origin, type(exc).__name__, exc), flush=True)
        for answer in answers:                               # outside the lock: a peer that does not read must not hold up the others
            reply(answer)

    def feed(self, sock, origin: str, reply) -> None:
        import threading
        decoder, buffer, stop = new_decoder(self.route, self.protocol, self.kind), bytearray(), threading.Event()
        every = float(self.spec.get("keepalive_s", 0))
        if every and hasattr(decoder, "keepalive"):          # what the source expects from us to keep the connection

            def keepalive() -> None:
                while not stop.wait(every):
                    try:
                        sock.sendall(decoder.keepalive())
                    except OSError:
                        return

            threading.Thread(target=keepalive, name=self.name + "-keepalive", daemon=True).start()
        try:
            while True:
                data = sock.recv(65536)
                if not data:
                    raise EOFError("connection closed")
                self.handle(decoder, buffer, data, origin, reply)
        finally:
            stop.set()

    def open(self) -> None:
        """Take the port of a listener. Called before the source's thread starts, so a port in use is an error at start, not a dead thread."""
        import socket
        if self.kind == "tcp_connect" or self.server is not None:
            return
        bind = os.environ.get(self.spec.get("bind_env", ""), "") or self.spec.get("bind", "127.0.0.1")
        udp = self.kind == "udp_listen"
        self.server = socket.socket(socket.AF_INET6 if ":" in bind else socket.AF_INET, socket.SOCK_DGRAM if udp else socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind((bind, self.port()))
        if not udp:
            self.server.listen(16)
        print("{}: {}listening on {}:{}".format(self.name, "UDP " if udp else "", bind, self.port()), flush=True)

    def run_udp(self) -> None:
        """Datagrams in: loopback unless a bind address is given; peers outside the allow list are dropped unless the source spec is `open`."""
        rules = [item.strip() for item in os.environ.get(self.spec.get("allow_env", ""), "").split(",") if item.strip()]
        sock = self.server
        decoder = new_decoder(self.route, self.protocol, self.kind)
        while True:
            data, address = sock.recvfrom(65535)
            if not ((self.spec.get("open") and not rules) or peer_allowed(address[0], rules)):
                continue
            try:
                self.handle(decoder, bytearray(), data, peer_name(address[0], rules), None)
            except Exception as exc:  # noqa: BLE001 — one bad datagram must not stop the listener
                print("{} error from {}: {}".format(self.name, address[0], exc), flush=True)

    def run(self) -> None:
        import socket
        self.open()
        if self.kind == "udp_listen":
            return self.run_udp()
        if self.kind == "tcp_connect":
            host = os.environ[self.spec["host_env"]]
            while True:
                sock = None
                try:
                    print("{}: connecting to {}:{}".format(self.name, host, self.port()), flush=True)
                    sock = socket.create_connection((host, self.port()), timeout=10)
                    sock.settimeout(self.timeout)
                    print("{}: connected".format(self.name), flush=True)
                    self.feed(sock, host, None)
                except (EOFError, OSError, TimeoutError, ValueError) as exc:
                    print("{}: connection error: {} - retry in {}s".format(self.name, exc, self.RECONNECT_S), flush=True)
                    time.sleep(self.RECONNECT_S)
                finally:
                    if sock is not None:
                        sock.close()
        rules = [item.strip() for item in os.environ.get(self.spec.get("allow_env", ""), "").split(",") if item.strip()]
        server = self.server
        import threading
        while True:
            conn, address = server.accept()
            peer = address[0]
            if not ((self.spec.get("open") and not rules) or peer_allowed(peer, rules)):
                print("{}: rejected unapproved peer {}".format(self.name, peer), flush=True)
                conn.close()
                continue
            with self.peers_lock:
                full = self.peers >= self.MAX_PEERS
                self.peers += 0 if full else 1
            if full:
                print("{}: turned away {}: {} peers already connected".format(self.name, peer, self.MAX_PEERS), flush=True)
                conn.close()
                continue
            threading.Thread(target=self.serve, args=(conn, peer, peer_name(peer, rules)), name="{}-{}".format(self.name, peer), daemon=True).start()

    def serve(self, conn, peer: str, origin: str) -> None:
        """One accepted connection, in its own thread, until the peer hangs up or goes quiet for the timeout."""
        print("{}: connected from {}{}".format(self.name, peer, "" if origin == peer else " (" + origin + ")"), flush=True)
        try:
            conn.settimeout(self.timeout)
            self.feed(conn, origin, conn.sendall if self.spec.get("reply") else None)
        except (EOFError, OSError, TimeoutError, ValueError) as exc:
            print("{}: peer {} disconnected: {}".format(self.name, peer, exc), flush=True)
        finally:
            conn.close()
            with self.peers_lock:
                self.peers -= 1


def worker(run, name: str) -> None:
    """Run a source in its own thread. A source that ends has failed: the whole program ends with it, so whoever supervises it starts it again
    (a process that runs on without its source looks healthy and passes nothing)."""
    import threading

    def body() -> None:
        try:
            run()
        except BaseException:  # noqa: BLE001 — whatever it was, say it and stop
            import traceback
            traceback.print_exc()
        print("{}: the source ended, stopping".format(name), flush=True)
        os._exit(1)

    threading.Thread(target=body, name=name, daemon=True).start()


def source_kind(route: dict) -> str:
    """Which source a route uses on this pod: its Zenoh key when the route's `key_source_env` variable is 1; else the first socket source whose
    address or port is set in the environment, or that the route marks `default`; else its Zenoh key."""
    if os.environ.get(route.get("key_source_env", "")) == "1":
        return "zenoh"
    for kind, spec in route.get("sources", {}).items():
        if os.environ.get(spec.get("host_env" if kind == "tcp_connect" else "port_env", "")) or spec.get("default"):
            return kind
    return "zenoh"


def zenoh_io() -> dict:
    from translator.fabric import payload_bytes, publish_dual, subscribe
    return {"subscribe": subscribe, "publish_dual": publish_dual, "payload_bytes": payload_bytes}


def run(names: list[str]) -> None:
    """Run the named routes (every route found under protocols/ when none is named) on one session. `route@source` names the source to use
    (`cat48@zenoh`, `cat48@udp_listen`) instead of letting the environment choose."""
    from translator.fabric import TOPIC_ROOT, connect

    routes = load_routes()
    names = names or sorted(routes)
    forced = dict(name.split("@", 1) for name in names if "@" in name)
    names = [name.split("@", 1)[0] for name in names]
    for name, kind in forced.items():
        if kind != "zenoh" and kind not in routes[name].get("sources", {}):
            raise SystemExit("{} has no source named {}".format(name, kind))
    session = connect("translator" if len(names) > 1 else names[0])
    io = zenoh_io()
    runners = []
    started = 0
    for name in names:
        kind = forced.get(name) or source_kind(routes[name])
        try:
            if kind == "zenoh":
                runners.append(RouteRunner(session, name, routes[name], TOPIC_ROOT, io))
            else:
                source = TcpSource(session, name, routes[name], TOPIC_ROOT, io, kind)
                source.open()
                worker(source.run, name)
            started += 1
        except (ValueError, KeyError, OSError) as exc:       # refused options (a profile not opted into) or a port in use do not stop the others
            print("{}: not started: {}".format(name, exc), flush=True)
    if not started:
        session.close()
        raise SystemExit("no route started")
    try:
        while True:
            time.sleep(60)
    except KeyboardInterrupt:
        pass
    finally:
        for runner in runners:
            runner.close()
        session.close()
