"""A router that joined a T2 without a gateway takes the gateway by itself when the T2 has one: once, from the CA of the T2 it joined, and nobody
touches the router. Runs on Linux, Windows and macOS."""
import json
import socket
import subprocess
import sys

import pytest
from https_ca import CA
from test_data_doors import free_port
from test_edge_managed import EDGE, NAME, TOP, clean_env, configure, files, join_file, logs, make, pem, started  # noqa: F401 - started is a fixture

SIGNER = 'who namespaces="git" ssh-ed25519 ' + "A" * 40 + "\n"
NAMES = "gateway[0-9]+"


@pytest.fixture
def rig(tmp_path):
    """Joined to a T2 without a gateway. The CA of the T2 answers."""
    class Rig:
        ca, efdi, state = CA(), make("efdi-root"), tmp_path / "state dir"

        def __init__(self):
            self.t2 = self.ca.root, self.ca.key
            self.server, self.pki = self.ca.serve(), {"t2": self.t2, "efdi": self.efdi, "gateway4": make("gateway4", self.efdi)}
            self.port = str(free_port(socket.SOCK_STREAM))
            self.options = {"options": {"x509": {"templateData": {"allowed_signers": SIGNER}}}}

        def join(self, port=7447, **changes):
            if not (self.state / "certs").exists():
                files(self.state / "certs" / "efdi", NAME, make(NAME, self.t2), self.t2)
            alone = {} if changes else {"gateway": False, "signers": [{"ca": pem(self.t2[0]), "names": ["u1-inter"]}]}
            path = join_file(tmp_path / "a.join.json", self.pki, port, ca_url=self.server.url, **alone, **changes)
            code, text, _ = configure(self.state, "--join", str(path), EDGE_LOCAL_PORTS="udp:50020", ZENOH_LOCAL_TCP_PORT=self.port)
            assert code == 0, text
            return self

        def has_gateway(self):
            self.server.shown, self.server.options = [pem(self.efdi[0])], self.options

        def adopt(self, *before):
            """What the running router does each quarter of an hour. `before`: Python that runs first."""
            code = "\n".join(["import os, runpy, sys", *before, f"sys.argv = [{str(EDGE)!r}, 'adopt']", f"runpy.run_path({str(EDGE)!r}, run_name='__main__')"])
            done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60,
                                  env=clean_env(EDGE_ENV_FILE=str(self.state / "edge.env"), EFDI_INSTALL_UNATTENDED="1"))
            return done.returncode, done.stdout + done.stderr

        def files(self):
            return {p.relative_to(self.state).as_posix(): p.read_bytes() for p in self.state.rglob("*") if p.is_file()}

        def mode(self):
            return next(line for line in (self.state / "edge.env").read_text().splitlines() if line.startswith("EDGE_MODE="))

        def signers(self):
            return json.loads((self.state / "command-signers.json").read_text())["signers"]
    return Rig()


def test_a_running_router_takes_the_gateway_and_obeys_it(rig, started):      # noqa: F811
    above = started.above(rig.t2)
    rig.join(above.tls)
    identity = {name: data for name, data in rig.files().items() if name.startswith("certs/")}
    rig.has_gateway()
    process = started(rig.state)
    assert above.ready(rig.pki, "gateway4"), logs(rig.state)
    assert rig.mode() == "EDGE_MODE=t2" and process.poll() is None
    assert {name: data for name, data in rig.files().items() if name.startswith("certs/")} == identity, "its key and certificate stay"
    assert above.tokens() >= {"edge-control", "zenoh"}, "by this its T2 sees that it may pass the data up"


def test_it_has_then_the_same_files_as_after_a_join_with_the_gateway(rig):
    rig.join()
    rig.has_gateway()
    code, text = rig.adopt()
    assert code == 0, text
    taken = rig.files()
    rig.join(allowed_signers=SIGNER)
    assert taken == rig.files() and rig.signers()[0]["pattern"] == NAMES and TOP in taken["zenoh/config.json5"].decode()


def test_without_a_gateway_at_the_t2_nothing_changes(rig):
    before = rig.join().files()
    code, text = rig.adopt()
    assert code == 0 and rig.files() == before, text


def test_a_t2_without_release_signers_still_gives_its_gateway(rig):
    rig.join()
    rig.has_gateway()
    rig.server.options = {}
    assert rig.adopt()[0] == 0 and rig.signers() and not (rig.state / "allowed_signers").exists()


@pytest.mark.parametrize("shown", ["two", "no CA", "not a root", "no certificate"])
def test_anything_but_one_root_is_refused(rig, shown):
    before = rig.join().files()
    rig.has_gateway()
    other = make("other-root")
    rig.server.shown = {"two": [pem(rig.efdi[0]), pem(other[0])], "no CA": [pem(rig.pki["gateway4"][0])], "not a root": [pem(make("efdi-root", other)[0])],
                        "no certificate": ["x"]}[shown]
    code, text = rig.adopt()
    assert code != 0 and "Traceback" not in text and rig.files() == before, text


def test_a_gateway_that_is_there_is_never_replaced(rig):
    """Neither the one of the join file nor one taken like this: a T2 names it once."""
    for changes in ({"allowed_signers": SIGNER}, {}):
        rig.join(**changes)
        rig.has_gateway()
        assert rig.adopt()[0] == 0
        before = rig.files()
        rig.server.shown, rig.server.asked = [pem(make("other-root")[0])], []
        assert rig.adopt()[0] == 0 and rig.files() == before and rig.server.asked == []
        rig.server.shown = []
        assert rig.adopt()[0] == 0 and rig.files() == before, "and never back to none"


@pytest.mark.parametrize("damage", ["", "{", "[]", '{"signers": null}'])
def test_a_damaged_list_of_signers_does_not_open_the_door_to_another_gateway(rig, damage):
    rig.join(allowed_signers=SIGNER)
    rig.has_gateway()
    (rig.state / "command-signers.json").write_text(damage)
    before = rig.files()
    assert rig.adopt()[0] == 0 and rig.files() == before and rig.server.asked == []


def test_a_router_that_joined_no_t2_asks_nobody(rig):
    rig.join()
    rig.has_gateway()
    (rig.state / "command-signers.json").unlink()
    before = rig.files()
    assert rig.adopt()[0] == 0 and rig.files() == before and rig.server.asked == []


def test_a_power_cut_at_any_file_is_finished_at_the_next_turn(rig):
    rig.has_gateway()
    whole, cuts = None, 0
    while True:
        rig.join()
        code, text = rig.adopt("real, left = os.replace, [%d]" % cuts, "def cut(*a):", "    if not left[0]: os._exit(9)", "    left[0] -= 1", "    real(*a)", "os.replace = cut")
        if code == 0:
            break
        assert code == 9, text
        assert not rig.signers(), "the file that names the gateway comes last"
        assert rig.adopt()[0] == 0
        done = {name: data for name, data in rig.files().items() if not name.endswith(".new")}
        assert whole in (None, done), cuts
        whole, cuts = done, cuts + 1
    assert cuts >= 5 and {name: data for name, data in rig.files().items() if not name.endswith(".new")} == whole
