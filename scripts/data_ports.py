#!/usr/bin/env python3
"""Check the ports an edge router shall take data from, before they are written into compose/.env (install.sh asks; standard library only).

  data_ports.py network 50000,50010 [--ours LIST] [--other LIST]    ports for sensors on the network
  data_ports.py local 54664,50020   [--ours LIST] [--other LIST]    ports inside this machine; a plain number is looked at: free = listen there for UDP,
                                                                    an AARTOS program answers = read from it. udp:PORT and aartos:PORT say it outright
  data_ports.py show                                                what other programs on this machine serve now
  data_ports.py find                [--ours LIST]                   the ports inside this machine that --ours names, and every AARTOS program that answers here

--ours: ports this router holds already (they are not in conflict with themselves). --other: ports given for the other kind.
Prints the setting, or the reason and exit code 2.
"""
import argparse
import concurrent.futures
import http.client
import json
import re
import socket
import subprocess
import sys

LOWEST, HIGHEST = 1024, 65535                        # below 1024: SSH, DNS, NTP, HTTP and the like
AARTOS_PORT = 54664                                  # its HTTP Server block, unless somebody changed it
RESERVED = {7447: "the router itself", 7448: "the router itself", 7449: "the router itself", 51820: "NetBird"}


def number(text: str) -> int:
    if not text.strip().isdecimal():
        raise ValueError("{!r} is not a port number".format(text.strip()))
    port = int(text)
    if port < LOWEST:
        raise ValueError("port {} belongs to the system: use {} or higher".format(port, LOWEST))
    if port > HIGHEST:
        raise ValueError("port {} does not exist: the highest is {}".format(port, HIGHEST))
    if port in RESERVED:
        raise ValueError("port {} is used by {}".format(port, RESERVED[port]))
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
        if line.strip().lower().startswith("tcp") and len(ends) == 2 and re.search(r"(:0|\.\*)$", ends[1]):
            ports.add(int(re.findall(r"\d+$", ends[0])[0]))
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
    ports = sorted(port for port in served_here() | {AARTOS_PORT} if port >= LOWEST and port not in RESERVED and port not in numbers_in(ours))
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
        if port.isdecimal() and int(port) >= LOWEST and int(port) not in RESERVED:
            program = re.search(r'\(\("([^"]+)"', line)
            print("    {}  {}  {}".format(fields[0], fields[4], program[1] if program else ""))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=("network", "local", "show", "find"))
    parser.add_argument("ports", nargs="?", default="")
    parser.add_argument("--ours", default="")
    parser.add_argument("--other", default="")
    args = parser.parse_args()
    if args.what == "show":
        show()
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
