#!/usr/bin/env python3
"""Check the ports an edge router shall take data from, before they are written into compose/.env (install.sh asks; standard library only).

  data_ports.py network 50000,50010 [--ours LIST] [--other LIST]    ports for sensors on the network
  data_ports.py local 54664,50020   [--ours LIST] [--other LIST]    ports inside this machine; a plain number is looked at: free = listen there for UDP,
                                                                    an AARTOS program answers = read from it. udp:PORT and aartos:PORT say it outright
  data_ports.py show                                                what other programs on this machine serve now
  data_ports.py find                [--ours LIST]                   the ports inside this machine that --ours names, and every AARTOS program that answers here
  data_ports.py find --listen 20    [--settings compose/.env]       listen 20 s for sensor data (Linux, asks sudo), show it, print the settings for what is new
                                                                    (for a sender whose port cannot be changed: all others send to the shared port, 50000)
  data_ports.py change              [--settings compose/.env]       the same on an installed router, and after a yes: write them, open the firewall, restart

--ours: ports this router holds already (they are not in conflict with themselves). --other: ports given for the other kind.
Prints the setting, or the reason and exit code 2.
"""
import argparse
import base64
import concurrent.futures
import http.client
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))                        # also with python3 -I
import port_search  # noqa: E402

LOWEST, HIGHEST = 1024, 65535                        # below 1024: SSH, DNS, NTP, HTTP and the like
SHARED_PORT = "50000"                                # the one port for everything that can be told where to send; the installers' default
AARTOS_PORT = 54664                                  # its HTTP Server block, unless somebody changed it
SETTINGS = Path(os.environ.get("EDGE_ENV_FILE") or HERE.parent / "compose" / ".env")


def reserved() -> dict[int, str]:
    """The ports that carry no sensor data: the router's own, as set (7447, 7448 unless changed; 7449 is Zenoh over QUIC), and NetBird's."""
    try:
        lines = SETTINGS.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        lines = []
    found = dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
    found.update(os.environ)
    own = [found.get(key, "").strip() or default for key, default in (("ZENOH_LISTEN_PORT", "7447"), ("ZENOH_LOCAL_TCP_PORT", "7448"))]
    return {**{int(port): "the router itself" for port in [*own, "7449"] if port.isdecimal()}, 51820: "NetBird"}


def number(text: str) -> int:
    if not text.strip().isdecimal():
        raise ValueError("{!r} is not a port number".format(text.strip()))
    port = int(text)
    if port < LOWEST:
        raise ValueError("port {} belongs to the system: use {} or higher".format(port, LOWEST))
    if port > HIGHEST:
        raise ValueError("port {} does not exist: the highest is {}".format(port, HIGHEST))
    if port in reserved():
        raise ValueError("port {} is used by {}".format(port, reserved()[port]))
    return port


def numbers_in(setting: str) -> set[int]:
    return {int(n) for n in re.findall(r"\d+", setting)}


def udp_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        if sys.platform == "win32":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True


def serves_tcp(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
    except OSError:
        return False
    return True


def listening(netstat: str) -> set[int]:
    """The TCP ports programs wait on, from `netstat -an` of Windows or macOS. The state is a translated word on Windows, so the empty far end tells."""
    ports = set()
    for line in netstat.splitlines():
        ends = re.findall(r"\s(\S*[:.](?:\d+|\*))(?=\s)", line + " ")
        port = re.search(r"\d+$", ends[0]) if len(ends) == 2 else None      # macOS lists a closed socket as *.* on both ends
        if port and line.strip().lower().startswith("tcp") and re.search(r"(:0|\.\*)$", ends[1]):
            ports.add(int(port[0]))
    return ports


def served_here() -> set[int]:
    if sys.platform != "linux":
        try:
            return listening(subprocess.run(["netstat", "-an"], capture_output=True, text=True, errors="replace").stdout)
        except OSError:
            return set()
    ports = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(table) as lines:
                rows = [line.split() for line in lines][1:]
        except OSError:
            continue
        ports |= {int(row[1].rpartition(":")[2], 16) for row in rows if row[3] == "0A"}      # 0A: listening
    return ports


def find(ours: str) -> str:
    kept = [item for item in ours.split(",") if item]
    ports = sorted(port for port in served_here() | {AARTOS_PORT} if port >= LOWEST and port not in reserved() and port not in numbers_in(ours))
    with concurrent.futures.ThreadPoolExecutor(32) as pool:
        return ",".join(kept + ["aartos:{}".format(port) for port, yes in zip(ports, pool.map(is_aartos, ports)) if yes])


def is_aartos(port: int) -> bool:
    """RTSA-Suite PRO's HTTP Server block answers these two with JSON; /sample is null while there is nothing to report."""
    try:
        answers = []
        for path in ("/healthstatus", "/sample"):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                connection.request("GET", path)
                response = connection.getresponse()
                answers.append(json.loads(response.read(1 << 20)) if response.status == 200 else False)
            finally:
                connection.close()
    except (OSError, ValueError, http.client.HTTPException):
        return False
    return isinstance(answers[0], dict) and (answers[1] is None or isinstance(answers[1], dict))


def network(item: str, ours: set[int]) -> tuple[int, str]:
    port = number(item)
    if port not in ours and not udp_is_free(port):
        raise ValueError("another program already receives on UDP port {}".format(port))
    return port, str(port)


def local(item: str, ours: dict[int, str]) -> tuple[int, str]:
    kind, _, rest = item.strip().rpartition(":")
    port = number(rest)
    if kind not in ("", "udp", "aartos"):
        raise ValueError("{!r}: write a port number, udp:PORT or aartos:PORT".format(item.strip()))
    if not kind and port in ours:
        kind = ours[port]
    if not kind and serves_tcp(port):
        if not is_aartos(port):
            raise ValueError("a program serves TCP port {}, and it is not AARTOS: this router cannot read its format".format(port))
        kind = "aartos"
        print("port {}: an AARTOS program answers, its data will be read".format(port), file=sys.stderr)
    kind = kind or "udp"
    if kind == "udp" and port not in ours:
        if not udp_is_free(port):
            raise ValueError("another program already receives on UDP port {}".format(port))
        print("port {}: free, the router will listen there for UDP from programs on this machine".format(port), file=sys.stderr)
    return port, "{}:{}".format(kind, port)


def show() -> None:
    try:
        done = subprocess.run(["ss", "-Hltunp"], capture_output=True, text=True)
    except OSError:                                  # only a help for the person who installs
        return
    for line in sorted(set(done.stdout.splitlines())):
        fields = line.split()
        port = fields[4].rpartition(":")[2] if len(fields) > 4 else ""
        if port.isdecimal() and int(port) >= LOWEST and int(port) not in reserved():
            program = re.search(r'\(\("([^"]+)"', line)
            print("    {}  {}  {}".format(fields[0], fields[4], program[1] if program else ""))


def heard(seconds: int) -> list:
    """port_search.py as root: only it sees the packets. The formats are named here, without root."""
    if sys.platform != "linux":
        print("This system gives no program the packets without a driver: name the ports yourself.", file=sys.stderr)
        return []
    command = ["/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable, "-I", str(HERE / "port_search.py"), str(seconds)]
    if os.geteuid() != 0:
        command = ["sudo", *([] if sys.stdin.isatty() else ["-n"]), *command]
    print("Listening {} s for data that reaches this machine...".format(seconds), file=sys.stderr, flush=True)
    try:
        done = subprocess.run(command, stdout=subprocess.PIPE, text=True, timeout=seconds + 120)
        rows = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        rows = None
    if rows is None:
        print("Could not listen (it needs root): name the ports yourself.", file=sys.stderr)
        return []
    for row in rows:
        row["samples"] = [base64.b64decode(sample) for sample in row["samples"]]
    return rows


def read_settings(path: str) -> dict:
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return {}
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))


def propose(seconds: int, now: dict) -> dict:
    """Shows what sends data here; the settings (old and new ports together) when there is something new, else {}."""
    had = {"UDP_INGRESS_PORT": now.get("UDP_INGRESS_PORT", "").strip() or SHARED_PORT, "EDGE_LOCAL_PORTS": now.get("EDGE_LOCAL_PORTS", "").strip()}
    had = {key: "" if value == "none" else value for key, value in had.items()}      # what is there stays: found ports are only added
    ours = had["UDP_INGRESS_PORT"] + "," + had["EDGE_LOCAL_PORTS"]
    rows = heard(seconds)
    port_search.drop_root()
    lines, settings = port_search.look(rows, seconds, ours=ours, allow=now.get("UDP_INGRESS_ALLOW_SOURCE", ""), free=udp_is_free)
    if lines:
        print("    {:<6} {:<10} {:<11} {:>7}  {:<5} {}".format("port", "arrives", "format", "per s", "take", "from"), file=sys.stderr)
        shown = sorted(lines, key=lambda item: (not item["take"], -item["pps"]))[:30]      # a flood fills the table: the chosen and the busiest
        for item in sorted(shown, key=lambda item: item["port"]):
            print("    {port:<6} {kind:<10} {format:<11} {pps:>7}  {take:<5} {from}{why}".format(
                **{**item, "take": "yes" if item["take"] else "no", "why": "  ({})".format(item["why"]) if item["why"] else ""}), file=sys.stderr)
        if len(lines) > len(shown):
            print("    and {} more ports, less busy".format(len(lines) - len(shown)), file=sys.stderr)
    else:
        print("    nothing new arrived", file=sys.stderr)
    aartos = [item for item in find(had["EDGE_LOCAL_PORTS"]).split(",") if item.startswith("aartos:") and item not in had["EDGE_LOCAL_PORTS"].split(",")]
    for item in aartos:
        print("    an AARTOS program answers: {}".format(item), file=sys.stderr)
    if aartos:
        settings["EDGE_LOCAL_PORTS"] = ",".join(filter(None, [*aartos, settings.get("EDGE_LOCAL_PORTS")]))
    for key, before in had.items():
        if key in settings:
            settings[key] = ",".join(filter(None, [before, settings[key]]))
    if not now.get("UDP_INGRESS_ALLOW_SOURCE") and had["UDP_INGRESS_PORT"]:
        settings.pop("UDP_INGRESS_ALLOW_SOURCE", None)      # nothing was set yet: the installer offers the whole LAN, not only the senders heard now
    return settings


def change(seconds: int, path: str) -> int:
    now = read_settings(path)
    if not now:
        print("{}: not there. Install the router first.".format(path), file=sys.stderr)
        return 2
    settings = propose(seconds, now)
    if not settings:
        return 0
    lines = ["{}={}".format(key, value) for key, value in settings.items()]
    print("\n".join(["", *lines]))
    try:
        answer = input("Write this into {}? [y/N]: ".format(path))
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        print("Nothing changed.")
        return 0
    target = Path(path).resolve()
    kept = [line for line in target.read_text(encoding="utf-8").splitlines() if line.split("=", 1)[0] not in settings]
    fresh = target.with_name(target.name + ".new")
    fresh.touch(mode=0o600)
    fresh.write_text("\n".join(kept + lines) + "\n", encoding="utf-8")
    fresh.chmod(target.stat().st_mode & 0o777)
    os.replace(fresh, target)
    print("Written: {}".format(target))
    if target != HERE.parent / "compose" / ".env":
        return 0
    ports = [port for port in settings.get("UDP_INGRESS_PORT", "").split(",") if port]
    if ports and os.path.exists("/etc/efdi/firewall.nft"):
        allow = settings.get("UDP_INGRESS_ALLOW_SOURCE") or now.get("UDP_INGRESS_ALLOW_SOURCE", "")
        root = [] if os.geteuid() == 0 else ["sudo"]
        if subprocess.run([*root, "python3", "-I", str(HERE / "firewall.py"), "--add",
                           *("udp/{}{}".format(port, "@" + allow if allow else "") for port in ports)]).returncode:
            print("The firewall did not open the ports: see above.", file=sys.stderr)
    if now.get("EDGE_INSTALLED_BY") == "edge.py":
        print("Restart the router now (its service, or Ctrl-C and `edge.py run`).")
        return 0
    for service in ["edge-udp-ingress"] + (["edge-translate"] if "aartos:" in settings.get("EDGE_LOCAL_PORTS", "") else []):
        subprocess.run([str(HERE / "stop.sh"), service], check=False)
    return subprocess.run([str(HERE / "start.sh"), "--restore"], check=False).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=("network", "local", "show", "find", "change"))
    parser.add_argument("ports", nargs="?", default="")
    parser.add_argument("--ours", default="")
    parser.add_argument("--other", default="")
    parser.add_argument("--listen", type=int, default=0, help="seconds (find, change)")
    parser.add_argument("--settings", default=str(HERE.parent / "compose" / ".env"))
    args = parser.parse_args()
    if args.what == "show":
        show()
        return 0
    if args.what == "change":
        return change(min(max(args.listen or 20, 1), 600), args.settings)
    if args.what == "find" and args.listen:
        for key, value in propose(min(max(args.listen, 1), 600), read_settings(args.settings)).items():
            print("{}={}".format(key, value))
        return 0
    if args.what == "find":
        print(find(args.ours))
        return 0
    if args.what == "network" and args.ports.strip().lower() == "none":
        print("none")
        return 0
    seen, settings = numbers_in(args.other), []
    try:
        for item in args.ports.split(","):
            if args.what == "network":
                port, setting = network(item, numbers_in(args.ours))
            else:
                port, setting = local(item, {int(p): k for k, p in re.findall(r"(udp|aartos):(\d+)", args.ours)})
            if port in seen:
                raise ValueError("port {} is given twice".format(port))
            seen.add(port)
            settings.append(setting)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    print(",".join(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
