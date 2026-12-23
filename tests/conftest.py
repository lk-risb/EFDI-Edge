"""A test must never reboot or power off the machine that runs it (edge_control.reboot() runs `sudo -n reboot || reboot` five seconds later)."""

import os
import pathlib
import subprocess
import tempfile

import pytest

os.environ.setdefault("EFDI_STATS_DIR", os.path.join(tempfile.gettempdir(), "efdi-test-stats"))      # not the user's own state directory

ROOT = pathlib.Path(__file__).resolve().parents[1]
# transformer/ (the program shared with the gateway and partners) on the path the way scripts/start.sh puts it; its folders appended last
# for the tests that import a moved module by its bare name.
import sys  # noqa: E402
for _sub in ("transformer/control", "transformer"):
    if str(ROOT / _sub) not in sys.path:
        sys.path.insert(0, str(ROOT / _sub))
for _sub in ("layers/vendors/tak", "layers/vendors/sitaware", "protocols/vendors/random", "protocols/vendors/asterix", "protocols/vendors/tak",
             "protocols/vendors/sitaware", "protocols/vendors/nffi", "protocols/vendors/sapient", "protocols/vendors/stanag", "protocols/vendors/aartos"):
    if str(ROOT / "transformer" / _sub) not in sys.path:
        sys.path.append(str(ROOT / "transformer" / _sub))
# So that every test file also passes when it runs alone.
for _sub in ("compose", "compose/control", "compose/generated"):
    if str(ROOT / _sub) not in sys.path:
        sys.path.append(str(ROOT / _sub))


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
