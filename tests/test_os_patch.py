"""scripts/_os.sh: the OS step never stops a code update; only missing packages are installed; unattended upgrades are security-only."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
STUBS = 'ok(){ echo "OK $*"; }; warn(){ echo "WARN $*"; }; spin_start(){ :; }; spin_stop(){ [ -z "$1" ] || echo "$1"; }\n'


def _run(script, tmp_path, path_extra=""):
    return subprocess.run(["bash", "-c", STUBS + ". {}/scripts/_os.sh\n{}".format(ROOT, script)], capture_output=True, text=True,
                          env={"PATH": str(tmp_path) + ":" + "/usr/bin:/bin", "EFDI_APT_PACKAGES": "pkg-one pkg-two", "HOME": str(tmp_path)})


def _fake(tmp_path, name, body):
    path = tmp_path / name
    path.write_text("#!/bin/bash\n" + body)
    path.chmod(0o755)


def test_a_failing_apt_only_warns_and_the_script_goes_on(tmp_path):
    _fake(tmp_path, "apt-get", "exit 100")
    out = _run("os_patch; echo rc=$?", tmp_path)
    assert "WARN OS patching failed" in out.stdout and "rc=1" in out.stdout


def test_only_missing_packages_are_installed_and_nothing_is_upgraded(tmp_path):
    _fake(tmp_path, "apt-get", 'echo "apt-get $*" >> {}/calls; exit 0'.format(tmp_path))
    _fake(tmp_path, "dpkg", '[ "$2" = pkg-one ] && exit 0 || exit 1')          # pkg-one present, pkg-two missing
    _fake(tmp_path, "id", "echo 0")
    out = _run("os_ensure_packages", tmp_path)
    calls = (tmp_path / "calls").read_text()
    assert "install -y pkg-two" in calls and "pkg-one" not in calls.split("install -y")[1] and "upgrade" not in calls, out.stdout


def test_update_sh_does_not_patch_the_os_unless_asked():
    text = (ROOT / "scripts/update.sh").read_text()
    assert "os_ensure_packages" in text and 'if [ "$OS_PATCH" = 1 ]' in text and 'apt-get" upgrade' not in text
