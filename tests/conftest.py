"""A test must never reboot or power off the machine that runs it (edge_control.reboot() runs `sudo -n reboot || reboot` five seconds later)."""

import pathlib
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def pytest_configure(config):
    """Generate the protobuf bindings on first use: they are not committed, and a fresh checkout otherwise fails to collect every test that imports them."""
    if not (ROOT / "compose" / "generated").exists():
        subprocess.run(["bash", str(ROOT / "scripts" / "generate-protobuf.sh")], check=False, capture_output=True)

_real_popen = subprocess.Popen
_HOST_STOPPERS = ("reboot", "poweroff", "shutdown", "halt")


@pytest.fixture(autouse=True)
def _never_stop_the_host(monkeypatch):
    def guarded(args, *a, **kw):
        text = args if isinstance(args, str) else " ".join(map(str, args))
        if any(word in text.split() or "(sudo -n " + word in text for word in _HOST_STOPPERS):
            raise AssertionError("test tried to stop the host: {!r}; mock subprocess.Popen".format(text))
        return _real_popen(args, *a, **kw)

    monkeypatch.setattr(subprocess, "Popen", guarded)
