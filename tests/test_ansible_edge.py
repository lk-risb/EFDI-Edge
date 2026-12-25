"""The edge playbook: an installed router is left as it is, and a router behind a T2 is installed from its join file."""
import hashlib
import os
import pathlib
import shutil
import subprocess

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
ROLES = ROOT / "ansible/roles"
# The docker and netbird roles are the same files here and in EFDI-Gateway: change both repositories and both tests together.
SHARED_ROLES = {"docker": "be95395deab8d7ac9f928fa4c62500a9164a010f286abbe8b3877d5095daec75",
                "netbird": "c7372ae691a44f53831e6127ee48db1fee6363c7a55c5f1b7285a7e7bf4945f0"}


@pytest.mark.parametrize("role", SHARED_ROLES)
def test_the_shared_roles_are_the_ones_the_gateway_has(role):
    assert hashlib.sha256((ROLES / role / "tasks/main.yml").read_bytes()).hexdigest() == SHARED_ROLES[role]


def ansible_playbook():
    return os.environ.get("ANSIBLE_PLAYBOOK") or shutil.which("ansible-playbook")


@pytest.mark.skipif(not ansible_playbook(), reason="ansible-core is not installed")
def test_a_run_changes_nothing_in_an_installed_router(tmp_path):
    installed = tmp_path / "edge"
    (installed / "compose").mkdir(parents=True)
    (installed / "compose/.env").write_text("PARTNER_NAMESPACE=a-edge\n")
    before = sorted(str(p) for p in installed.rglob("*"))
    (tmp_path / "play.yml").write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "roles": ["efdi_edge"], "vars": {
        "efdi_repo_dir": str(installed), "efdi_state_dir": str(installed / "state"), "efdi_repo_url": str(tmp_path / "none"), "efdi_reinstall": False,
        "ansible_become": False}}]))
    (tmp_path / "ansible.cfg").write_text("[defaults]\n")
    done = subprocess.run([ansible_playbook(), "-i", "localhost,", "-c", "local", str(tmp_path / "play.yml")], capture_output=True, text=True, timeout=120,
                          env={**os.environ, "ANSIBLE_ROLES_PATH": str(ROLES), "ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg")})
    assert done.returncode == 0, done.stdout + done.stderr
    assert sorted(str(p) for p in installed.rglob("*")) == before
    assert "changed=0" in done.stdout


def test_no_full_upgrade_unless_asked():
    upgrade = yaml.safe_load((ROLES / "edge_base/tasks/main.yml").read_text())[0]["ansible.builtin.apt"]["upgrade"]
    assert "edge_os_full_upgrade | default(false)" in upgrade


def test_behind_a_t2_no_netbird_or_docker_and_the_join_file_is_used():
    play = yaml.safe_load((ROOT / "ansible/playbooks/edge.yml").read_text())[0]
    conditions = {r["role"]: r.get("when", "") for r in play["roles"] if isinstance(r, dict)}
    assert conditions["netbird"] == conditions["docker"] == "efdi_join_file is not defined"
    join = (ROLES / "efdi_edge/tasks/join.yml").read_text()
    assert "scripts/edge.py, install, --join" in join and "efdi-edge.service" in join


def test_group_vars_load_with_an_external_inventory():
    beside = ROOT / "ansible/playbooks/group_vars"
    assert beside.is_symlink() and (beside / "edges/main.yml").is_file()


def test_a_used_join_file_on_the_router_is_not_replaced_once_it_has_its_certificate():
    """edge.py takes the one-time token out of the file: putting the original back after a half-finished install would spend a used token."""
    tasks = yaml.safe_load((ROLES / "efdi_edge/tasks/join_file.yml").read_text())
    copy = next(t for t in tasks if t.get("ansible.builtin.copy", {}).get("dest", "").endswith("/join.json"))
    stat = next(t for t in tasks if t.get("ansible.builtin.stat", {}).get("path", "").endswith("-cert.pem"))
    assert stat["register"] == "efdi_join_cert" and copy["when"] == "not efdi_join_cert.stat.exists"


def tasks_of(path):
    for task in yaml.safe_load(path.read_text()):
        yield task
        yield from task.get("block", [])


@pytest.mark.parametrize("role", ["netbird", "edge_verify"])
def test_what_only_reads_runs_in_check_mode_too(role):
    reads = [t for t in tasks_of(ROLES / role / "tasks/main.yml")
             if t.get("changed_when") is False and {"ansible.builtin.command", "ansible.builtin.shell"} & set(t)]
    assert reads and not [t["name"] for t in reads if t.get("check_mode") is not False]


def test_check_mode_stops_cleanly_on_a_new_router():
    play = yaml.safe_load((ROLES.parent / "playbooks/edge.yml").read_text())[0]
    stop = next(t for t in play["pre_tasks"] if t.get("ansible.builtin.meta") == "end_host")
    assert stop["when"] == ["ansible_check_mode", "not efdi_in_place.stat.exists"]


def test_a_router_that_does_not_run_says_what_to_do():
    """After an install that stopped half way the play skips the installer, so the last check must name the way out."""
    said = next(t for t in tasks_of(ROLES / "edge_verify/tasks/main.yml") if "ansible.builtin.assert" in t)["ansible.builtin.assert"]["fail_msg"]
    assert "efdi_reinstall=true" in said


def run_play(tmp_path, tasks, edge_vars):
    """The edge role's tasks on two local stand-ins: the router and its T2, whose t2.py writes the join file where it is called."""
    t2, edge = tmp_path / "inter", tmp_path / "edge"
    if not t2.exists():
        (t2 / "compose/venv/bin").mkdir(parents=True)
        (edge / "state").mkdir(parents=True)
        python = t2 / "compose/venv/bin/python"
        python.write_text(f'#!/bin/sh\necho "$@" >> {t2}/called\npwd >> {t2}/cwd\nshift 3\nprintf \'{{"name": "%s", "token": "t0"}}\' "$1" > "$1.join.json"\n')
        python.chmod(0o755)
    host = {"ansible_connection": "local", "efdi_repo_dir": str(edge), "efdi_state_dir": str(edge / "state"), **edge_vars}
    (tmp_path / "hosts.yml").write_text(yaml.safe_dump({"all": {"hosts": {"a-edge": host, "inter1": {"ansible_connection": "local", "inter_dir": str(t2)}}}}))
    (tmp_path / "play.yml").write_text(yaml.safe_dump([{"hosts": "a-edge", "gather_facts": False, "tasks": tasks}]))
    (tmp_path / "ansible.cfg").write_text("[defaults]\n")
    done = subprocess.run([ansible_playbook(), "-i", str(tmp_path / "hosts.yml"), str(tmp_path / "play.yml")], capture_output=True, text=True, timeout=120,
                          env={**os.environ, "ANSIBLE_ROLES_PATH": str(ROLES), "ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg")})
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout, t2, edge


@pytest.mark.skipif(not ansible_playbook(), reason="ansible-core is not installed")
def test_the_join_file_comes_from_the_t2_by_itself_and_does_not_stay_there(tmp_path):
    tasks = [{"ansible.builtin.include_role": {"name": "efdi_edge", "tasks_from": "join_file"}}]
    said, t2, edge = run_play(tmp_path, tasks, {"efdi_t2": "inter1", "efdi_join_file": ""})
    assert (t2 / "called").read_text().split() == [str(t2 / "scripts/t2.py"), "add", "--inventory", "a-edge"]
    assert '"name": "a-edge"' in (edge / "state/join.json").read_text() and (edge / "state/join.json").stat().st_mode & 0o777 == 0o600
    assert not pathlib.Path((t2 / "cwd").read_text().strip()).exists()
    assert "t0" not in said


@pytest.mark.skipif(not ansible_playbook(), reason="ansible-core is not installed")
def test_a_router_with_its_certificate_asks_the_t2_for_nothing(tmp_path):
    cert = tmp_path / "edge/state/certs/efdi/a-edge-cert.pem"
    tasks = [{"ansible.builtin.include_role": {"name": "efdi_edge", "tasks_from": "join_file"}}]
    run_play(tmp_path, tasks, {"efdi_t2": "inter1", "efdi_join_file": ""})
    cert.parent.mkdir(parents=True)
    cert.write_text("x")
    _, t2, _ = run_play(tmp_path, tasks, {"efdi_t2": "inter1", "efdi_join_file": ""})
    assert len((t2 / "called").read_text().splitlines()) == 1


def test_a_router_with_a_t2_in_the_inventory_needs_no_join_file_from_a_person():
    play = yaml.safe_load((ROOT / "ansible/playbooks/edge.yml").read_text())[0]
    fact = next(t for t in play["pre_tasks"] if "ansible.builtin.set_fact" in t)
    assert fact["ansible.builtin.set_fact"] == {"efdi_join_file": ""} and fact["when"] == ["efdi_t2 is defined", "efdi_join_file is not defined"]
    assert "join_file.yml" in (ROLES / "efdi_edge/tasks/join.yml").read_text()
