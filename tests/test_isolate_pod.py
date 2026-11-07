"""scripts/router/isolate-pod.sh: the egress allowlist of an isolated pod (dry run only; applying needs root and iptables)."""
import pathlib
import subprocess

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "router" / "isolate-pod.sh"


def run(*args):
    return subprocess.run(["sh", str(SCRIPT), *args], capture_output=True, text=True)


def test_default_is_deny_with_only_the_listed_destinations():
    out = run("--gateway-ip", "100.64.10.204", "--ca", "100.64.10.2", "--dns", "100.64.10.1")
    assert out.returncode == 0
    rules = [line for line in out.stdout.splitlines() if "-A EFDI-POD-EGRESS" in line]
    assert rules[-1].endswith("-j DROP")                                    # everything else is dropped, last
    accepts = [line for line in rules if line.endswith("-j ACCEPT")]
    assert any("-d 100.64.10.204 -p tcp --dport 7447" in line for line in accepts)
    assert any("-d 100.64.10.2 -p tcp --dport 9000" in line for line in accepts)
    assert not any("7449" in line for line in accepts)                      # QUIC only when asked
    assert not any("-d 0.0.0.0" in line or " -d " not in line for line in accepts if "ctstate" not in line)


def test_quic_is_opt_in_and_hook_goes_first_in_docker_user():
    out = run("--gateway-ip", "100.64.10.204", "--quic").stdout
    assert "-p udp --dport 7449 -j ACCEPT" in out
    assert "iptables -I DOCKER-USER 1 -s 172.31.77.0/24 -j EFDI-POD-EGRESS" in out


def test_refuses_bad_input_and_missing_gateway():
    assert run().returncode != 0
    assert run("--gateway-ip", "gateway.example.org").returncode != 0         # names are not accepted: an address is what is checked
    assert run("--gateway-ip", "100.64.10.204", "--gateway-port", "70000").returncode != 0
    assert run("--gateway-ip", "100.64.10.204", "--bogus").returncode != 0


def test_remove_takes_the_chain_out():
    out = run("--remove").stdout
    assert "iptables -X EFDI-POD-EGRESS" in out and "-A EFDI-POD-EGRESS" not in out
