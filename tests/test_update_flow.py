"""scripts/update.sh run as a whole in a throwaway checkout, with stand-ins for the router, Python and the other scripts: whatever a step
answers, a router that was running before the update runs after it."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REAL = ("update.sh", "_spinner.sh", "_release.sh", "_deps.sh", "cleanup_stale_pycache.sh", "_lan.sh")


def _script(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(0o755)


@pytest.fixture
def checkout(tmp_path):
    repo, log = tmp_path / "repo", tmp_path / "calls"
    for name in REAL:
        (repo / "scripts").mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / "scripts" / name, repo / "scripts" / name)
    for name in ("start.sh", "stop.sh", "health.sh", "ensure-tools.sh", "install-journald-cap.sh", "install-crl-fetch.sh"):
        _script(repo / "scripts" / name, f'echo "{name} $*" >> {log}\n[ "${{FAIL:-}}" != "{name}" ]')
    _script(repo / "scripts" / "_os.sh", "os_ensure_packages() { :; }; os_auto_security() { :; }; os_patch() { :; }")
    _script(repo / "scripts" / "_zenoh.sh", f"""zenoh_mode() {{ echo "${{ROUTER:-native}}"; }}; zenoh_is_up() {{ true; }}
zenoh_down() {{ echo router-down >> {log}; }}
zenoh_up() {{ echo router-up >> {log}; [ "${{FAIL:-}}" != router ] || [ "$(grep -c router-up {log})" -gt 1 ]; }}
zenoh_restart() {{ zenoh_up; }}; dump_service_logs() {{ :; }}""")
    state = tmp_path / "state"
    (state / "zenoh").mkdir(parents=True)
    (state / "zenoh" / "config.json5").write_text("{}")
    (repo / "compose").mkdir()
    (repo / "compose" / "requirements.txt").write_text("")
    (repo / "compose" / ".env").write_text(f"POD_STATE_DIR={state}\nPARTNER_NAMESPACE=a-edge\nGATEWAY_WEBUI_URL=\nEFDI_CERT_DIR=\nBUNDLE_DIR={state}\n")
    # `python3 <script>` answers what PATCHED says for the three config steps; pip and the session check just work
    fake = f"""case "$*" in
 *patch_acl.py*|*mesh_config.py*|*crl_config.py*) echo "changed, backup {state}/zenoh/config.bak"; cp {state}/zenoh/config.json5 {state}/zenoh/config.bak; exit "${{PATCHED:-0}}";;
esac
exit 0"""
    _script(repo / "compose" / "venv" / "bin" / "python3", fake)
    _script(tmp_path / "bin" / "python3", fake)
    _script(tmp_path / "bin" / "docker", f"""echo "docker $*" >> {log}
case "$*" in info*) echo /;; *" build "*) [ "${{FAIL:-}}" != build ];; esac""")
    _script(tmp_path / "bin" / "sudo", 'exec "$@"')
    _script(tmp_path / "bin" / "getent", "exit 0")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "-C", str(repo)]
    (repo / ".gitignore").write_text("compose/.env\ncompose/venv/\n")
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(tmp_path / "origin.git")], check=True)
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "one"], ["remote", "add", "origin", str(tmp_path / "origin.git")], ["push", "-q", "-u", "origin", "main"]):
        subprocess.run(git + args, check=True, capture_output=True)

    def update(without="", **env):
        settings = repo / "compose" / ".env"
        settings.write_text("".join(line for line in settings.read_text().splitlines(True) if not without or not line.startswith(without + "=")))
        path = f"{tmp_path / 'bin'}:/usr/bin:/bin"
        done = subprocess.run(["bash", str(repo / "scripts" / "update.sh"), "--yes"], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                              env={"PATH": path, "HOME": str(tmp_path), "EFDI_OS_AUTO_SECURITY": "0", "EFDI_ROOT": "", **env})
        return done.returncode, log.read_text().splitlines() if log.exists() else [], done.stdout + done.stderr
    return update


def _runs(calls: list[str]) -> bool:
    """The router came up again, and the services after it."""
    return "router-up" in calls[calls.index("router-down"):] and calls[-1 - calls[::-1].index("start.sh --restore")] == "start.sh --restore" \
        and len(calls) - 1 - calls[::-1].index("start.sh --restore") > calls.index("router-down")


def test_an_update_with_nothing_to_patch_ends_with_everything_running(checkout):
    code, calls, text = checkout()
    assert code == 0 and _runs(calls), text[-1500:]


def test_the_router_image_is_built_while_the_old_router_still_runs(checkout):
    """Building it takes minutes: the data stops only for the restart."""
    code, calls, text = checkout(ROUTER="docker", EFDI_UPDATE_MIN_FREE_MB="0")
    built = next(i for i, line in enumerate(calls) if line.endswith(" build zenoh-router"))
    assert code == 0 and built < calls.index("router-down"), "\n".join(calls) + text[-1500:]


def test_a_router_image_that_does_not_build_touches_nothing(checkout):
    code, calls, text = checkout(ROUTER="docker", FAIL="build", EFDI_UPDATE_MIN_FREE_MB="0")
    assert any(line.endswith(" build zenoh-router") for line in calls), text[-1500:]
    assert code != 0 and "router-down" not in calls, "\n".join(calls) + text[-1500:]


def test_a_patched_router_config_does_not_end_the_update(checkout):
    """The three config steps answer 10 for "patched". That ended the script after the shutdown: a remote router stayed off the network."""
    code, calls, text = checkout(PATCHED="10")
    assert code == 0 and _runs(calls), text[-1500:]


@pytest.mark.parametrize("step", ["router", "install-journald-cap.sh", "health.sh"])
def test_a_step_that_fails_after_the_shutdown_leaves_the_router_running(checkout, step):
    _, calls, text = checkout(FAIL=step)
    assert _runs(calls), text[-1500:]


def test_a_config_step_that_crashes_is_a_warning(checkout):
    code, calls, text = checkout(PATCHED="1")
    assert code == 0 and _runs(calls), text[-1500:]


@pytest.mark.parametrize("line", ["GATEWAY_WEBUI_URL", "PARTNER_NAMESPACE", "EFDI_CERT_DIR"])
def test_a_setting_that_is_not_in_the_env_file_does_not_end_the_update(checkout, line):
    """Started without a terminal (by the gateway) the script reads these three; a missing line ended it before the download, without a word."""
    code, calls, text = checkout(without=line)
    assert code == 0 and _runs(calls), text[-1500:]


def test_an_update_takes_the_secrets_of_the_removed_control_agent_out_of_the_settings(checkout, tmp_path):
    settings = next(tmp_path.glob("**/compose/.env"))
    settings.write_text(settings.read_text() + "EFDI_CONTROL_TOKEN=made-up\nZENOH_ADMIN_SECRET_KEY=made-up\nUDP_INGRESS_PORT=50000\n")
    code, calls, text = checkout()
    assert code == 0 and _runs(calls), text[-1500:]
    assert "made-up" not in settings.read_text() and "UDP_INGRESS_PORT=50000" in settings.read_text()


@pytest.mark.parametrize("router", ["native", "docker"])
def test_the_steps_are_counted_right(checkout, router):
    """A step was added, the total beside it was not."""
    code, _, text = checkout(ROUTER=router)
    shown = re.findall(r"\[(\d+)/(\d+)\] [^\n]+\.\.\.", text)
    assert code == 0 and [int(n) for n, _ in shown] == list(range(1, len(shown) + 1)) and {int(total) for _, total in shown} == {len(shown)}, shown
