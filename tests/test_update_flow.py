"""scripts/update.sh run as a whole in a throwaway checkout, with stand-ins for the router, Python and the other scripts: whatever a step
answers, a router that was running before the update runs after it."""
import hashlib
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
    for name in ("start.sh", "stop.sh", "health.sh", "install-journald-cap.sh", "install-crl-fetch.sh"):
        _script(repo / "scripts" / name, f'echo "{name} $*" >> {log}\n[ "${{FAIL:-}}" != "{name}" ]')
    # start.sh leaves a pid file for a program of the list, and it lives
    with open(repo / "scripts" / "start.sh", "a", encoding="utf-8") as file:
        file.write(f'[ -z "${{EFDI_RESTORE_RUNNING:-}}" ] || echo {os.getpid()} > {tmp_path}/state/.pids/edge-control.pid\n[ "${{FAIL:-}}" != start.sh ]\n')
    _script(repo / "scripts" / "_os.sh", "os_ensure_packages() { :; }; os_auto_security() { :; }; os_patch() { :; }")
    _script(repo / "scripts" / "_zenoh.sh", f"""zenoh_mode() {{ echo "${{ROUTER:-native}}"; }}; zenoh_is_up() {{ true; }}
zenoh_down() {{ echo router-down >> {log}; }}
zenoh_up() {{ echo router-up >> {log}; [ "${{FAIL:-}}" != router ] || [ "$(grep -c router-up {log})" -gt 1 ]; }}
zenoh_restart() {{ zenoh_up; }}; dump_service_logs() {{ :; }}""")
    state = tmp_path / "state"
    (state / "zenoh").mkdir(parents=True)
    (state / ".pids").mkdir()
    (state / "zenoh" / "config.json5").write_text("{}")
    (repo / "compose").mkdir()
    (repo / "compose" / "requirements.txt").write_text("")
    (repo / "compose" / ".env").write_text(f"POD_STATE_DIR={state}\nPARTNER_NAMESPACE=a-edge\nGATEWAY_WEBUI_URL=\nEFDI_CERT_DIR=\nBUNDLE_DIR={state}\n")
    # `python3 <script>` answers what PATCHED says for the three config steps; pip and the session check just work
    fake = f"""case "$*" in
 *patch_acl.py*|*mesh_config.py*|*crl_config.py*) echo "changed, backup {state}/zenoh/config.bak"; cp {state}/zenoh/config.json5 {state}/zenoh/config.bak; exit "${{PATCHED:-0}}";;
 *"-m pip"*) all="$*"; echo "pip ${{all#*-m pip }}" >> {log}; case "$*" in *--dry-run*) [ -z "${{NEW_PACKAGES:-}}" ];; *download*) [ "${{FAIL:-}}" != download ];; esac; exit;;
 *edge.py*) all="$*"; echo "edge.py ${{all#*edge.py }}" >> {log}; exit;;
esac
exit 0"""
    _script(repo / "compose" / "venv" / "bin" / "python3", fake)
    _script(tmp_path / "bin" / "python3", fake)
    _script(tmp_path / "bin" / "docker", f"""echo "docker $*" >> {log}
case "$*" in info*) echo /;; *" config --images "*) echo the-image;; "image inspect the-image") [ -n "${{HAS_IMAGE:-}}" ];; *" build "*) [ "${{FAIL:-}}" != build ];; esac""")
    _script(tmp_path / "bin" / "sudo", 'exec "$@"')
    _script(tmp_path / "bin" / "getent", "exit 0")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "-C", str(repo)]
    (repo / ".gitignore").write_text("compose/.env\ncompose/venv/\n")
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(tmp_path / "origin.git")], check=True)
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "one"], ["remote", "add", "origin", str(tmp_path / "origin.git")], ["push", "-q", "-u", "origin", "main"]):
        subprocess.run(git + args, check=True, capture_output=True)

    def update(*words, without="", **env):
        settings = repo / "compose" / ".env"
        settings.write_text("".join(line for line in settings.read_text().splitlines(True) if not without or not line.startswith(without + "=")))
        path = f"{tmp_path / 'bin'}:/usr/bin:/bin"
        done = subprocess.run(["bash", str(repo / "scripts" / "update.sh"), "--yes", *words], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                              env={"PATH": path, "HOME": str(tmp_path), "EFDI_OS_AUTO_SECURITY": "0", "EFDI_ROOT": "", "EFDI_LOOK_S": "0.1", **env})
        return done.returncode, log.read_text().splitlines() if log.exists() else [], done.stdout + done.stderr
    return update


def _runs(calls: list[str]) -> bool:
    """The router came up again, and the services after it."""
    return "router-up" in calls[calls.index("router-down"):] and calls[-1 - calls[::-1].index("start.sh --restore")] == "start.sh --restore" \
        and len(calls) - 1 - calls[::-1].index("start.sh --restore") > calls.index("router-down")


def test_an_update_with_nothing_to_patch_ends_with_everything_running(checkout):
    code, calls, text = checkout()
    assert code == 0 and _runs(calls), text[-1500:]


def test_the_health_check_looks_at_the_router_and_not_at_the_code():
    """A lint note on a script made every update of a machine with shellcheck end as failed, and the update itself installed shellcheck."""
    commands = [line for line in (ROOT / "scripts" / "health.sh").read_text().splitlines() if not line.lstrip().startswith("#")]
    assert not re.search(r"shellcheck|gitleaks|git diff|bash -n", "\n".join(commands))
    assert "shellcheck" not in re.search(r"^EFDI_APT_PACKAGES=.*$", (ROOT / "scripts" / "_os.sh").read_text(), re.M)[0]


def test_the_router_image_is_built_while_the_old_router_still_runs(checkout):
    """Building it takes minutes: the data stops only for the restart."""
    code, calls, text = checkout(ROUTER="docker", EFDI_UPDATE_MIN_FREE_MB="0")
    built = next(i for i, line in enumerate(calls) if line.endswith(" build zenoh-router"))
    assert code == 0 and built < calls.index("router-down"), "\n".join(calls) + text[-1500:]


def test_new_python_packages_are_fetched_while_the_old_router_still_runs(checkout):
    """Over a weak link that takes minutes, and a link that is cut leaves everything as it was."""
    code, calls, text = checkout(NEW_PACKAGES="1")
    fetched = next(i for i, line in enumerate(calls) if line.startswith("pip download "))
    installed = next(line for line in calls[calls.index("router-down"):] if line.startswith("pip install "))
    assert code == 0 and fetched < calls.index("router-down") and "--no-index" in installed and _runs(calls), "\n".join(calls) + text[-1500:]


def test_packages_that_can_not_be_fetched_touch_nothing(checkout):
    code, calls, text = checkout(NEW_PACKAGES="1", FAIL="download")
    assert code != 0 and "router-down" not in calls, "\n".join(calls) + text[-1500:]


def test_nothing_is_fetched_when_the_packages_are_here(checkout):
    code, calls, _ = checkout()
    assert code == 0 and not any(line.startswith("pip download") for line in calls)


def test_a_router_of_edge_py_is_updated_by_edge_py(checkout, tmp_path):
    """This script would look for its services in the wrong place and stop nothing it knows."""
    settings = next(tmp_path.glob("**/compose/.env"))
    settings.write_text(settings.read_text() + "EDGE_INSTALLED_BY=edge.py\n")
    code, calls, text = checkout("--to", "v2")
    assert code == 0 and calls == ["edge.py update --yes --to v2"], "\n".join(calls) + text[-1500:]


def test_a_router_image_that_is_here_is_not_built_again(checkout):
    """From source it takes half an hour and hundreds of megabytes: an edge in the field that got its image from elsewhere has no build cache."""
    code, calls, text = checkout(ROUTER="docker", HAS_IMAGE="1", EFDI_UPDATE_MIN_FREE_MB="0")
    assert code == 0 and "router-down" in calls and not any(" build " in line for line in calls), "\n".join(calls) + text[-1500:]


def test_a_changed_router_image_has_a_new_name():
    """An update builds an image only when none has its name: with the old name it would keep the old router."""
    folder = ROOT / "compose" / "zenoh-router"
    files = sorted(p for p in folder.rglob("*") if p.is_file())
    digest = hashlib.sha256(b"".join(str(p.relative_to(folder)).encode() + p.read_bytes() for p in files)).hexdigest()[:16]
    image = re.search(r"image: \S*(efdi-zenoh-router:[^}\s]+)", (ROOT / "compose" / "docker-compose.yml").read_text())[1]
    assert (image, digest) == ("efdi-zenoh-router:1.10.2-pq-crl-acl-3", "5e2257c148f6a4c6"), "give the image a new name in docker-compose.yml, then write both here"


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


def test_the_note_of_the_finished_version_is_on_the_disk_at_the_end(checkout, tmp_path):
    """A power cut in the next half minute left files empty."""
    _script(tmp_path / "bin/sync", f'echo "sync $(cat {tmp_path}/state/deployed-commit 2>/dev/null)" >> {tmp_path}/calls')
    git, _ = _offer(tmp_path, "health.sh", "true\n")
    code, calls, text = checkout()
    assert code == 0 and "sync " in calls and calls.index("sync ") < calls.index("router-down") and calls[-1] == f"sync {git('rev-parse', 'HEAD')}", (calls, text[-1500:])


def _offer(tmp_path, script: str, text: str) -> tuple:
    """The origin gets a newer version with this at the end of one script. -> (git in the checkout, the commit it is on now)"""
    repo = tmp_path / "repo"

    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
                               "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()
    before = git("rev-parse", "HEAD")
    with open(repo / "scripts" / script, "a", encoding="utf-8") as file:
        file.write(text)
    git("commit", "-qam", "newer")
    git("push", "-q", "origin", "main")
    git("reset", "-q", "--hard", before)
    return git, before


@pytest.mark.parametrize("finished_before", [False, True])
def test_a_release_whose_router_does_not_start_is_taken_back(checkout, tmp_path, finished_before):
    """Nobody is beside an edge in the field, and without its router no command reaches it."""
    if finished_before:
        assert checkout()[0] == 0
        (tmp_path / "calls").unlink()
    git, before = _offer(tmp_path, "_zenoh.sh", "zenoh_up() { return 1; }\n")
    code, calls, text = checkout()
    assert code != 0 and "The version before runs again" in text, text[-2500:]
    assert git("rev-parse", "HEAD") == before and git("status", "--porcelain") == "" and _runs(calls), text[-2500:]


def test_a_release_that_runs_stays_when_the_health_check_finds_something(checkout, tmp_path):
    """A full disk or a NetBird that is down is no fault of the release."""
    git, before = _offer(tmp_path, "health.sh", "exit 1\n")
    code, calls, text = checkout()
    assert code != 0 and git("rev-parse", "HEAD") != before and _runs(calls), text[-2500:]


def test_a_release_whose_programs_die_is_taken_back(checkout, tmp_path):
    """start.sh starts them and says yes; the router runs, so the health check is content, and the edge sends nothing."""
    (tmp_path / "state/.pids/edge-control.pid").write_text(str(os.getpid()))
    git, before = _offer(tmp_path, "start.sh", f"echo 4194999 > {tmp_path}/state/.pids/edge-control.pid\n")
    code, calls, text = checkout()
    assert code != 0 and "edge-control" in text and "The version before runs again" in text, text[-2500:]
    assert git("rev-parse", "HEAD") == before and _runs(calls)


def test_a_program_that_the_new_version_does_not_have_is_no_fault(checkout, tmp_path):
    (tmp_path / "state/.pids/old-one.pid").write_text(str(os.getpid()))
    git, before = _offer(tmp_path, "stop.sh", f"rm -f {tmp_path}/state/.pids/old-one.pid\n")
    code, _, text = checkout()
    assert code == 0 and git("rev-parse", "HEAD") != before, text[-2500:]


@pytest.mark.parametrize("story, dead", [("lives", ""), ("comes back", ""), ("dies again and again", "x"), ("gone", "x")])
def test_who_counts_as_dead(tmp_path, story, dead):
    """The supervisor starts a program again: one that lives at two looks in a row is well."""
    look = {"lives": "echo $$ > x.pid", "comes back": '[ $n -lt 4 ] && echo 4194999 > x.pid || echo $$ > x.pid',
            "dies again and again": "[ $((n % 2)) = 0 ] && echo 4194999 > x.pid || echo $$ > x.pid", "gone": "echo 4194999 > x.pid"}[story]
    done = subprocess.run(["bash", "-euc", f'. "{ROOT}/scripts/_release.sh"; n=0; sleep() {{ n=$((n + 1)); {look}; }}; release_dead . x,unknown'],
                          cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0 and done.stdout.strip() == dead, done


def test_the_way_back_asks_no_server_for_a_password():
    """A terminal: the question for the token would wait while the router is down."""
    text = (ROOT / "scripts" / "update.sh").read_text()
    assert text.index('if [ "$ROLLBACK" = 0 ] && [ -t 0 ] && [ -t 1 ]; then') < text.index("ls-remote origin")


def test_the_way_back_goes_to_the_version_that_ran_before_and_not_to_an_older_one(checkout, tmp_path):
    """A version that runs but whose check at the end finds something, such as a full disk, never counts as finished."""
    assert checkout()[0] == 0
    git, _ = _offer(tmp_path, "health.sh", "exit 1\n")
    assert checkout()[0] != 0
    ran = git("rev-parse", "HEAD")
    assert ran == git("rev-parse", "origin/main")
    git, before = _offer(tmp_path, "_zenoh.sh", "zenoh_up() { return 1; }\n")
    code, _, text = checkout()
    assert code != 0 and git("rev-parse", "HEAD") == before == ran, text[-2500:]


def test_a_version_that_finished_here_once_is_started_again_and_not_left(checkout, tmp_path):
    """An update of the same version that meets a passing fault, such as a busy Docker, must not end on an older version."""
    assert checkout()[0] == 0
    git, _ = _offer(tmp_path, "health.sh", "true\n")
    assert checkout()[0] == 0
    now = git("rev-parse", "HEAD")
    (tmp_path / "calls").unlink()
    code, calls, text = checkout("--force", FAIL="start.sh")
    assert code != 0 and git("rev-parse", "HEAD") == now, text[-2500:]


def test_a_fault_after_a_way_back_never_leads_to_the_version_that_failed(checkout, tmp_path):
    """B does not run, so A is back, but its check at the end finds something. A forced update of A then meets a passing fault: not B again."""
    git, before = _offer(tmp_path, "_zenoh.sh", "zenoh_up() { return 1; }\n")
    assert checkout()[0] != 0
    assert git("rev-parse", "HEAD") == before
    bad = git("rev-parse", "origin/main")
    git("push", "-q", "-f", "origin", f"{before}:main")
    code, _, text = checkout("--force", FAIL="start.sh")
    assert code != 0 and git("rev-parse", "HEAD") == before != bad, text[-2500:]


def test_the_way_back_needs_no_server(checkout, tmp_path):
    git, before = _offer(tmp_path, "health.sh", "true\n")
    assert checkout()[0] == 0 and git("rev-parse", "HEAD") != before
    (tmp_path / "origin.git").rename(tmp_path / "gone")
    code, _, text = checkout("--rollback")
    assert code == 0 and git("rev-parse", "HEAD") == before, text[-2500:]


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
