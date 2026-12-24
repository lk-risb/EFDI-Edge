"""scripts/confine.sh on a router: whoever takes over a service that reads data from outside gets neither Docker, sudo, the router's key nor the program files."""

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKS = shutil.which("unshare") and subprocess.run(["unshare", "--user", "--map-current-user", "--keep-caps", "--mount", "true"], capture_output=True).returncode == 0
needs_namespaces = pytest.mark.skipif(not WORKS, reason="this system allows no user namespaces")

PROBE = """
import ctypes, json, os, socket, sys
def try_to_write(path):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as handle:
            handle.write("x")
    except OSError:
        pass
def can_list(path):
    try:
        return bool(os.listdir(path))
    except OSError:
        return False
libc = ctypes.CDLL(None)
libc.unshare(0x10020000)      # a namespace of its own gives back every capability, but not the hidden folders
libc.umount2(b"/run", 2)
libc.mount(None, b"/", None, 4128, None)
state = os.environ["POD_STATE_DIR"]
out = {"pid": os.getpid(), "argv": sys.argv[1:], "keys": [n for _, _, names in os.walk(".") for n in names if n.endswith("-key.pem")],
       "compose": sorted(os.listdir("compose")), "secrets": sorted(k for k in os.environ if k in ("NETBIRD_SETUP_KEY", "BACKUP_PASSPHRASE_FILE")),
       "outside": can_list("/proc/%s/root/run" % os.environ["OUTSIDE_PID"]) or can_list("/proc/%s/root/etc" % os.environ["OUTSIDE_PID"])}
for path in ("scripts/start.sh", "compose/.env", "compose/control/agent.py", state + "/.pids/x.pid", state + "/launcher-state.env", state + "/zenoh/config.json5",
             state + "/update-history.jsonl", state + "/stats/a.json", state + "/integrations/radar/sites.json"):
    try_to_write(path)
s = socket.socket(socket.AF_UNIX)
try:
    s.connect("/var/run/docker.sock")
    out["docker"] = True
except OSError:
    out["docker"] = False
print(json.dumps(out))
"""


@pytest.fixture
def tree():
    with tempfile.TemporaryDirectory(dir="/var/tmp") as folder:      # not /tmp: a service gets an empty one of its own
        root = pathlib.Path(folder) / "edge"
        for name in ("scripts", "home", "compose/bridges", "compose/control", "compose/state/.pids", "compose/state/stats", "compose/state/integrations/radar"):
            (root / name).mkdir(parents=True)
        shutil.copy(ROOT / "scripts" / "confine.sh", root / "scripts")
        for name in ("scripts/start.sh", "compose/.env", "compose/control/agent.py", "compose/state/launcher-state.env", "compose/state/update-history.jsonl"):
            (root / name).write_text("")
        for name in ("compose/state/zenoh/tls/router-key.pem", "compose/state/zenoh/config.json5", "compose/certs/efdi/site-a-edge-key.pem"):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text("k")
        yield root


def run(tree, name):
    done = subprocess.Popen([str(tree / "scripts" / "confine.sh"), name, sys.executable, "-c", PROBE, "--port", "1"], cwd=tree, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={**os.environ, "PYTHONPATH": "", "HOME": str(tree / "home"), "POD_STATE_DIR": str(tree / "compose/state"), "NETBIRD_SETUP_KEY": "k",
                                 "BACKUP_PASSPHRASE_FILE": "f", "EFDI_CERT_DIR": str(tree / "compose/certs/efdi"), "OUTSIDE_PID": str(os.getpid())})
    out, err = done.communicate(timeout=30)
    assert done.returncode == 0, err
    changed = sorted(str(p.relative_to(tree)) for p in tree.rglob("*") if p.is_file() and p.name != "confine.sh" and p.read_text().endswith("x"))
    return json.loads(out), done.pid, changed          # changed: on the real disk, not in the empty folders the service was given


KEPT = ["compose/state/integrations/radar/sites.json", "compose/state/stats/a.json"]


@needs_namespaces
@pytest.mark.parametrize("name", ["edge-udp-ingress", "edge-translate-cat48", "presence"])
def test_a_taken_over_service_reaches_neither_docker_nor_keys_nor_the_program(tree, name):
    seen, pid, changed = run(tree, name)
    assert seen["docker"] is False and seen["keys"] == [] and seen["secrets"] == [] and seen["outside"] is False
    assert seen["compose"] == ["bridges", "control", "state"]
    assert changed == KEPT                                                       # only what services keep
    assert seen["pid"] == pid and seen["argv"] == ["--port", "1"]                # pid files and stop.sh rely on this


UNCONFINED = r"supervisor\.py|renew-step-identities\.sh"


@needs_namespaces
def test_a_state_file_that_is_replaced_at_that_moment_does_not_stop_the_start(tree):
    """Another program writes its state files anew all the time: seen on a real start, the service then did not come up."""
    state, stop = tree / "compose" / "state", threading.Event()

    def writer():
        while not stop.is_set():
            (state / "last-known-time.new").write_text("1")
            os.replace(state / "last-known-time.new", state / "last-known-time")
            time.sleep(0.005)
    thread = threading.Thread(target=writer)
    thread.start()
    try:
        env = {**os.environ, "HOME": str(tree / "home"), "POD_STATE_DIR": str(state)}
        starts = [subprocess.run(["bash", str(tree / "scripts" / "confine.sh"), "presence", "true"], env=env, capture_output=True, text=True) for _ in range(25)]
    finally:
        stop.set()
        thread.join()
    assert [start.stderr for start in starts if start.returncode] == []


@needs_namespaces
def test_it_starts_a_service_inside_a_linux_container(tree):
    """There the numbers of the users differ from those the kernel writes in its mount table: a full remount gives such a number back and is refused."""
    env = {**os.environ, "HOME": str(tree / "home"), "POD_STATE_DIR": str(tree / "compose/state")}
    done = subprocess.run(["unshare", "--user", "--map-root-user", "bash", str(tree / "scripts" / "confine.sh"), "presence", "touch", str(tree / "compose/new")],
                          env=env, capture_output=True, text=True)
    assert "Read-only file system" in done.stderr, done.stderr                   # it ran, and compose/ is still closed


def test_every_service_starts_through_it():
    start = (ROOT / "scripts" / "start.sh").read_text()
    direct = [line.strip() for line in start.splitlines() if "exec setsid" in line and "confine.sh" not in line]
    assert len(direct) == 2 and all(re.search(UNCONFINED, line) for line in direct), direct


def test_the_list_of_services_with_more_rights_is_the_same_in_the_health_check():
    names = "admin-control|supervisor|router-watchdog|cert-renewer|swarm-cert-renewer|edge-control)"
    for script in ("confine.sh", "health.sh"):
        assert names in (ROOT / "scripts" / script).read_text(), script


@needs_namespaces
def test_a_folder_that_goes_away_at_that_moment_does_not_stop_the_start(tree):
    """compose/generated.* is replaced when the message contracts change, which is right when an update starts everything."""
    gone, tools = tree / "compose" / "generated.old", tree / "tools"
    gone.mkdir()
    tools.mkdir()
    (tools / "mount").write_text(f"""#!/bin/bash
if [[ "$*" == *generated.old* ]]; then echo now >&2; while [ -e "$2" ]; do sleep 0.01; done; fi
exec {shutil.which("mount")} "$@"
""")
    (tools / "mount").chmod(0o755)
    service = subprocess.Popen([str(tree / "scripts" / "confine.sh"), "cot-in", "echo", "started"], cwd=tree, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env={**os.environ, "HOME": str(tree / "home"), "PATH": f"{tools}:{os.environ['PATH']}", "POD_STATE_DIR": str(tree / "compose/state")})
    assert service.stderr.readline() == "now\n"
    gone.rename(tree / "elsewhere")
    out, err = service.communicate(timeout=20)
    assert out == "started\n", err
