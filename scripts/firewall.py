#!/usr/bin/env python3
"""What may come into an edge router on Debian: nothing but the ports given here. Used by bootstrap.sh, install.sh and the Ansible playbook; as root by hand:

  python3 scripts/firewall.py --settings compose/.env                  open SSH and the ports of this router, nothing else, now and after a restart
  python3 scripts/firewall.py tcp/22 udp/50000@192.168.1.0/29          the same with ports given here; both forms go together
  python3 scripts/firewall.py --add udp/50001@10.0.0.5/32               one more port: every rule that is there stays
  python3 scripts/firewall.py --print tcp/22 udp/50000@192.168.1.0/29  only show the rules

PROTOCOL/PORT@NETWORK[,NETWORK]. Without a network: the private ranges and NetBird. A table of its own: Debian's /etc/nftables.conf starts with "flush
ruleset", which would wipe the rules of Docker and NetBird, so it is not used. Outgoing traffic is not limited. Standard library only.
"""
import argparse
import ipaddress
import os
import pathlib
import re
import shutil
import subprocess
import sys

DEFAULT = "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10"
RULES, UNIT = pathlib.Path("/etc/efdi/firewall.nft"), pathlib.Path("/etc/systemd/system/efdi-firewall.service")
UNIT_TEXT = f"""[Unit]
Description=EFDI edge firewall (inbound default deny, table inet efdi_fw)
DefaultDependencies=no
Before=network-pre.target shutdown.target
Wants=network-pre.target
Conflicts=shutdown.target
After=local-fs.target
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f {RULES}
ExecStop=/usr/sbin/nft delete table inet efdi_fw
[Install]
WantedBy=multi-user.target
"""


def parse(text: str) -> tuple[str, int, list]:
    found = re.fullmatch(r"(tcp|udp)/([0-9]{1,5})(?:@(.+))?", text)
    if not found or not 0 < int(found[2]) < 65536 or text.endswith("@"):
        raise ValueError(f"{text!r}: write tcp/22 or udp/50000@192.168.1.0/29")
    return found[1], int(found[2]), [ipaddress.IPv4Network(net.strip(), strict=False) for net in (found[3] or DEFAULT).split(",")]


def from_settings(path: str) -> list[str]:
    """The ports in compose/.env of install.sh, or in edge.env of edge.py."""
    values = dict(line.split("=", 1) for line in pathlib.Path(path).read_text().splitlines() if "=" in line and not line.startswith("#"))
    ports = [port.strip() for port in values.get("UDP_INGRESS_PORT", "").split(",") if port.strip() not in ("", "none")]
    senders = values.get("UDP_INGRESS_ALLOW_SOURCE", "").strip()
    mesh = values.get("EDGE_MODE") == "gateway" and values.get("EDGE_INSTALLED_BY") != "edge.py"      # the other edges connect to this one, over NetBird
    port, net = values.get("ZENOH_LISTEN_PORT") or "7447", values.get("EDGE_MESH_NET") or "100.64.0.0/10"      # the defaults: NetBird
    return ["tcp/22", *([f"tcp/{port}@{net}"] if mesh else []), *(f"udp/{port}" + (f"@{senders}" if senders else "") for port in ports)]


def ruleset(opens: list) -> str:
    lines = [f"    ip saddr {{ {', '.join(map(str, nets))} }} {protocol} dport {port} accept" for protocol, port, nets in opens]
    return "\n".join([
        "# EFDI edge: nothing comes in but the ports below. Written by scripts/firewall.py.",
        "table inet efdi_fw", "delete table inet efdi_fw", "table inet efdi_fw {", "  chain input {",
        "    type filter hook input priority 0; policy drop;", "    iif lo accept", "    ct state established,related accept", "    ct state invalid drop",
        "    meta l4proto { icmp, ipv6-icmp, igmp } accept", "    udp sport 67 udp dport 68 accept", "    udp sport 547 udp dport 546 accept", *lines, "  }", "}", ""])


def opened(text: str) -> list:
    """The ports of a rule file this script wrote."""
    return [(protocol, int(port), [ipaddress.IPv4Network(net.strip()) for net in nets.split(",")])
            for nets, protocol, port in re.findall(r"ip saddr \{ (.*) \} (tcp|udp) dport ([0-9]+) accept", text)]


def merge(now: list, more: list) -> list:
    return now + [rule for rule in more if rule not in now]


def shut_out(sessions: list[str], opens: list) -> list[str]:
    """The addresses among `sessions` (SSH, lines of `ss -Htn`) that could not log in again."""
    def split(end):
        address, port = end.rsplit(":", 1)
        found = ipaddress.ip_address(address.strip("[]").split("%")[0])
        return getattr(found, "ipv4_mapped", None) or found, int(port)
    lost = []
    for line in sessions:
        (_, port), (peer, _) = map(split, line.split()[2:4])
        if not any((protocol, allowed) == ("tcp", port) and any(peer in net for net in nets) for protocol, allowed, nets in opens):
            lost.append(str(peer))
    return lost


def ssh_sessions() -> list[str]:
    lines = subprocess.run(["ss", "-Htnp", "state", "established"], check=True, capture_output=True, text=True).stdout.splitlines()
    return [line for line in lines if '"sshd' in line]


def main(arguments: list[str]) -> int:
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--print", action="store_true", dest="show")
    cli.add_argument("--settings", metavar="FILE")
    cli.add_argument("--add", action="store_true", help="keep the rules that are there and add these")
    cli.add_argument("open", nargs="*", metavar="PROTOCOL/PORT@NETWORK")
    given = cli.parse_args(arguments)
    try:
        opens = [parse(rule) for rule in (from_settings(given.settings) if given.settings else []) + given.open]
    except (OSError, ValueError) as exc:
        print(f"firewall: {exc}", file=sys.stderr)
        return 2
    if given.add:
        if not RULES.exists():
            print("firewall: there is none to add to (this script did not set one here)", file=sys.stderr)
            return 2
        opens = merge(opened(RULES.read_text()), opens)
    if not any(protocol == "tcp" and port == 22 for protocol, port, _ in opens):
        print("firewall: tcp/22 is missing: nobody could log in with SSH", file=sys.stderr)
        return 2
    if given.show:
        print(ruleset(opens), end="")
        return 0
    if not shutil.which("nft"):
        print("firewall: nothing changed. There is no nft here: install nftables, for example sudo apt install nftables", file=sys.stderr)
        return 2
    lost = shut_out(ssh_sessions(), opens)
    if lost:
        print(f"firewall: nothing changed. These SSH sessions could not log in again: {', '.join(lost)}. Add tcp/<port>@<address>/32", file=sys.stderr)
        return 1
    text, before = ruleset(opens), (RULES.read_text() if RULES.exists() else "")
    subprocess.run(["nft", "-c", "-f", "-"], input=text, text=True, check=True)
    RULES.parent.mkdir(mode=0o755, exist_ok=True)
    RULES.write_text(text)
    UNIT.write_text(UNIT_TEXT)
    os.chmod(UNIT, 0o644)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "-q", "efdi-firewall"], check=True)
    subprocess.run(["systemctl", "restart", "efdi-firewall"], check=True)
    print("firewall: unchanged" if text == before else "firewall: set")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
