"""After the install folder moved (old path kept as a symlink), start.sh must still recognise a service started through the old
path and stop.sh must still stop it (copied from EFDI-Gateway tests/test_launcher_orphans.py, 2026-12-10)."""
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(shutil.which("bash") is None or not Path("/proc/self").exists(),
                                reason="needs bash and /proc")


def _alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:                                    # a zombie is dead for our purposes
        return Path("/proc/{}/stat".format(pid)).read_text().split()[2] != "Z"
    except OSError:
        return False


def _spawn(script_path, *args, ignore_term=False):
    trap = 'trap "" TERM; ' if ignore_term else ""
    proc = subprocess.Popen(["bash", "-c", trap + "while :; do sleep 0.2; done", str(script_path), *args],
                            start_new_session=True)
    time.sleep(0.3)                         # let bash install the trap before anyone signals it
    return proc


def _reap(*procs):
    for proc in procs:
        if proc.poll() is None:
            os.kill(proc.pid, signal.SIGKILL)
        proc.wait()


def _bash_functions(text, *names):
    out = []
    for name in names:
        match = re.search(r"^{}\(\) \{{.*?^\}}$".format(re.escape(name)), text, re.S | re.M)
        assert match, name
        out.append(match.group(0))
    return "\n".join(out)


def _moved_install(tmp_path):
    """The install folder moved and the old path is a symlink to the new one (gateway4, 2026-12-10)."""
    real = tmp_path / "gateway"
    (real / "compose/bridges").mkdir(parents=True)
    (real / "scripts").mkdir()
    old = tmp_path / "efdi-router"
    old.symlink_to(real)
    return real, old


def test_start_sh_recognises_a_service_started_through_the_old_install_path(tmp_path):
    real, old = _moved_install(tmp_path)
    functions = _bash_functions((ROOT / "scripts/start.sh").read_text(), "_canon", "is_bridge_pid")
    running = _spawn(old / "compose/bridges/relay_bridge.py")
    try:
        script = 'COMPOSE_DIR="{}"; SCRIPT_DIR="{}"\n{}\nis_bridge_pid {} bridges/relay_bridge.py && echo same; ' \
                 'is_bridge_pid {} && echo efdi'.format(real / "compose", real, functions, running.pid, running.pid)
        out = subprocess.run(["bash", "-c", script], timeout=30, capture_output=True, text=True).stdout.split()
        assert out == ["same", "efdi"]
    finally:
        _reap(running)


def test_stop_sh_stops_a_service_started_through_the_old_install_path(tmp_path):
    real, old = _moved_install(tmp_path)
    shutil.copy(ROOT / "scripts/stop.sh", real / "scripts/stop.sh")
    pid_dir = real / "state/.pids"
    pid_dir.mkdir(parents=True)
    running = _spawn(old / "compose/svc.py")
    (pid_dir / "svc.pid").write_text(str(running.pid))
    try:
        subprocess.run(["bash", str(real / "scripts/stop.sh"), "native"], check=True, timeout=30,
                       env={**os.environ, "POD_STATE_DIR": str(real / "state"), "STOP_GRACE_S": "1"}, capture_output=True)
        running.wait(timeout=5)
        assert not _alive(running.pid)
    finally:
        _reap(running)


def _spawn_route(old):
    """A transformer route as start.sh starts it: the venv's python3 (a symlink) and compose/../transformer/main.py."""
    (old / "compose/venv/bin").mkdir(parents=True)
    (old / "compose/venv/bin/python3").symlink_to(shutil.which("python3"))
    (old.resolve() / "transformer").mkdir()
    return subprocess.Popen([str(old / "compose/venv/bin/python3"), "-c", "import time; time.sleep(60)",
                             str(old / "compose/../transformer/main.py"), "cat34@zenoh"], start_new_session=True)


def test_start_sh_recognises_a_transformer_route_through_the_old_install_path(tmp_path):
    # 2026-12-10: canonicalising the whole path sent compose/../transformer outside compose/ and the venv python3 to
    # /usr/bin, so the 15 routes looked foreign: stop.sh left them running and start.sh started second copies.
    real, old = _moved_install(tmp_path)
    functions = _bash_functions((ROOT / "scripts/start.sh").read_text(), "_canon", "is_bridge_pid")
    route = _spawn_route(old)
    time.sleep(0.3)
    try:
        script = 'COMPOSE_DIR="{}"; SCRIPT_DIR="{}"\n{}\nis_bridge_pid {} ../transformer/main.py && echo same; ' \
                 'is_bridge_pid {} && echo efdi'.format(real / "compose", real, functions, route.pid, route.pid)
        out = subprocess.run(["bash", "-c", script], timeout=30, capture_output=True, text=True).stdout.split()
        assert out == ["same", "efdi"]
    finally:
        _reap(route)


def test_stop_sh_stops_a_transformer_route_started_through_the_old_install_path(tmp_path):
    real, old = _moved_install(tmp_path)
    shutil.copy(ROOT / "scripts/stop.sh", real / "scripts/stop.sh")
    pid_dir = real / "state/.pids"
    pid_dir.mkdir(parents=True)
    route = _spawn_route(old)
    time.sleep(0.3)
    (pid_dir / "asterix-cat34.pid").write_text(str(route.pid))
    try:
        subprocess.run(["bash", str(real / "scripts/stop.sh"), "native"], check=True, timeout=30,
                       env={**os.environ, "POD_STATE_DIR": str(real / "state"), "STOP_GRACE_S": "1"}, capture_output=True)
        route.wait(timeout=5)
        assert not _alive(route.pid)
    finally:
        _reap(route)
