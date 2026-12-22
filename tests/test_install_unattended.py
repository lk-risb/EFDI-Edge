"""scripts/install.sh without a terminal: an answer that cannot be used ends the install with its reason, it is never asked for again for ever;
an install that has to wait for a reboot is not reported as done."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GOOD = {"EFDI_INSTALL_UNATTENDED": "1", "EFDI_INSTALL_YES": "1", "EFDI_INSTALL_ACTION": "reconfigure", "EFDI_INSTALL_CONNECT": "no", "EFDI_NETWORK_ISOLATED": "1",
        "EFDI_OS_AUTO_SECURITY": "0", "GATEWAY_WEBUI_URL": "https://gateway.example.org", "PARTNER_NAMESPACE": "a-edge", "ZENOH_FABRIC_ENDPOINT": "tls/192.0.2.1:7447"}


def _script(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(0o755)


@pytest.fixture
def install(tmp_path):
    repo, tools = tmp_path / "repo", tmp_path / "bin"
    shutil.copytree(ROOT / "scripts", repo / "scripts")
    (repo / "compose").mkdir()
    shutil.copy(ROOT / "compose" / "docker-compose.yml", repo / "compose" / "docker-compose.yml")
    _script(tools / "sudo", 'exec "$@"')
    _script(tools / "docker", 'echo "Docker version 1.0, build x"')
    _script(tools / "getent", "exit 2")
    for name in ("gcc", "shellcheck", "gitleaks", "envsubst", "dnf", "apt-get"):
        _script(tools / name, "exit 0")

    def run(**extra):
        done = subprocess.run(["bash", str(repo / "scripts" / "install.sh")], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL, start_new_session=True,
                              env={"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(tmp_path), "USER": "op", "POD_STATE_DIR": str(tmp_path / "state"), **GOOD, **extra})
        return done.returncode, done.stdout + done.stderr
    run.tools = tools
    return run


@pytest.mark.parametrize("answer,reason", [({"POD_STATE_DIR": "relative/dir"}, "must be an absolute path"), ({"ZENOH_FABRIC_ENDPOINT": "tls/nowhere.example.org:7447"}, "does not resolve")])
def test_a_bad_answer_ends_the_install_with_its_reason(install, answer, reason):
    code, text = install(**answer)
    assert code == 2 and text.count(reason) == 1, text[-800:]


def test_waiting_for_a_reboot_is_not_a_success(install):
    if shutil.which("apt-get", path="/usr/bin:/bin"):
        pytest.skip("this host has apt: the dnf branch is not taken")
    (install.tools / "apt-get").unlink()
    _script(install.tools / "needs-restarting", "exit 1")
    assert install()[0] == 3
