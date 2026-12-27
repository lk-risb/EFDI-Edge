"""The edge playbook: an installed router is left as it is, and a router behind a T2 is installed from its join file."""
import hashlib
import json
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
    said, t2, edge = run_play(tmp_path, JOIN, {"efdi_t2": "inter1", "efdi_join_file": ""})
    assert (t2 / "called").read_text().split() == [str(t2 / "scripts/t2.py"), "add", "--inventory", "a-edge"]
    assert '"name": "a-edge"' in (edge / "state/join.json").read_text() and (edge / "state/join.json").stat().st_mode & 0o777 == 0o600
    assert not pathlib.Path((t2 / "cwd").read_text().strip()).exists()
    assert "t0" not in said


def authority(name):
    """The certificate of a T2's CA."""
    done = subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-keyout", "/dev/null", "-subj", f"/CN={name}"],
                          capture_output=True, text=True, check=True)
    return done.stdout


JOIN = [{"ansible.builtin.include_role": {"name": "efdi_edge", "tasks_from": name}} for name in ("join_due", "join_file")]


def joined(tmp_path, mine, theirs, mine_gateway=False, their_gateway=False, **edge_vars):
    """How often the T2 made a join file for a router that holds a certificate of the CA `mine`, while its T2 has the CA `theirs`."""
    run_play(tmp_path, [], {})
    pki, state = tmp_path / "inter/state/pki", tmp_path / "edge/state"
    pki.mkdir(parents=True)
    (tmp_path / "inter/compose/.env").write_text(f"POD_STATE_DIR={pki.parent}\n")
    if theirs:
        (pki / "ca.pem").write_text(theirs)
    if their_gateway:
        (pki / "efdi-ca.pem").write_text("x")
    if mine:
        (state / "certs/efdi").mkdir(parents=True)
        (state / "certs/efdi/a-edge-cert.pem").write_text("x")
        (state / "certs/efdi/efdi-ca-root.pem").write_text(mine)
        (state / "join.json").write_text("used, without its token")
    if mine_gateway:
        (state / "command-ca-gateway.pem").write_text("x")
    run_play(tmp_path, JOIN, {"efdi_t2": "inter1", "efdi_join_file": "", **edge_vars})
    called = tmp_path / "inter/called"
    return len(called.read_text().splitlines()) if called.exists() else 0


needs_ansible = pytest.mark.skipif(not ansible_playbook(), reason="ansible-core is not installed")


@needs_ansible
@pytest.mark.parametrize("gateway", [False, True])
def test_a_router_of_this_t2_asks_it_for_nothing(tmp_path, gateway):
    """Also not with a used file: edge.py took the one-time token out of it, and the original would spend a used token."""
    ca = authority("inter1")
    assert joined(tmp_path, ca, ca, gateway, gateway) == 0
    assert (tmp_path / "edge/state/join.json").read_text() == "used, without its token"


@needs_ansible
def test_a_new_router_joins(tmp_path):
    assert joined(tmp_path, None, authority("inter1")) == 1


@needs_ansible
def test_a_router_whose_t2_was_built_again_or_is_another_one_joins_again(tmp_path):
    """The play said ok, and the router stayed cut off with a certificate that nobody takes."""
    assert joined(tmp_path, authority("inter1"), authority("inter1")) == 1
    assert '"name": "a-edge"' in (tmp_path / "edge/state/join.json").read_text()


@needs_ansible
def test_a_router_from_before_its_t2_had_a_gateway_joins_again(tmp_path):
    """Until then the T2 holds its data back."""
    ca = authority("inter1")
    assert joined(tmp_path, ca, ca, mine_gateway=False, their_gateway=True) == 1


@needs_ansible
def test_a_t2_that_lost_its_gateway_does_not_turn_the_approval_off(tmp_path):
    """A T2 restored without efdi-ca.pem says "alone": a new join would delete who commands this router, and its data would go up without approval."""
    ca = authority("inter1")
    assert joined(tmp_path, ca, ca, mine_gateway=True, their_gateway=False) == 0


@needs_ansible
def test_a_t2_that_does_not_answer_leaves_its_router_as_it_is(tmp_path):
    ca = authority("inter1")
    assert joined(tmp_path, ca, ca, efdi_t2="gone") == 0


@needs_ansible
def test_a_t2_whose_ca_cannot_be_read_leaves_its_router_as_it_is(tmp_path):
    assert joined(tmp_path, authority("inter1"), None) == 0


@needs_ansible
@pytest.mark.parametrize("same", [True, False])
def test_a_join_file_from_a_person_counts_only_for_another_t2(tmp_path, same):
    mine, other = authority("inter1"), authority("inter1")
    der = subprocess.run(["openssl", "x509", "-outform", "DER"], input=(mine if same else other).encode(), capture_output=True, check=True).stdout
    given = tmp_path / "given.json"
    given.write_text(json.dumps({"name": "a-edge", "ca_fingerprint": hashlib.sha256(der).hexdigest(), "gateway": False, "token": "t1"}))
    assert joined(tmp_path, mine, other, efdi_join_file=str(given)) == 0
    assert ("t1" in (tmp_path / "edge/state/join.json").read_text()) is not same


def test_an_installed_router_that_joins_again_gets_no_new_code_and_starts_again():
    main = yaml.safe_load((ROLES / "efdi_edge/tasks/main.yml").read_text())
    install = next(t for t in main if t["name"] == "Install")
    assert "efdi_join_due" in install["when"] and "not ansible_check_mode" in install["when"]
    join = yaml.safe_load((ROLES / "efdi_edge/tasks/join.yml").read_text())
    for name in ("Check out EFDI-Edge", "Firewall"):
        assert next(t for t in join if t["name"] == name)["when"] == "not efdi_env_file.stat.exists or efdi_reinstall | default(false) | bool"
    assert join[-1]["ansible.builtin.systemd_service"]["state"] == "restarted"


def test_a_router_with_a_t2_in_the_inventory_needs_no_join_file_from_a_person():
    play = yaml.safe_load((ROOT / "ansible/playbooks/edge.yml").read_text())[0]
    fact = next(t for t in play["pre_tasks"] if "ansible.builtin.set_fact" in t)
    assert fact["ansible.builtin.set_fact"] == {"efdi_join_file": ""} and fact["when"] == ["efdi_t2 is defined", "efdi_join_file is not defined"]
    assert "join_file.yml" in (ROLES / "efdi_edge/tasks/join.yml").read_text()
