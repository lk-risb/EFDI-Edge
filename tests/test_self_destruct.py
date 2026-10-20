"""scripts/self-destruct.sh: dry run by default, a typed confirmation, only EFDI paths, a readme.txt left behind."""

import os
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "self-destruct.sh"
HOST_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "router" / "self-destruct-host.sh"
LINES = {"ha, gotcha", "you really thought?", "nice try, fam", "syke"}
PHRASE = 'WIPE ' + Path('/proc/sys/kernel/hostname').read_text().strip()


@pytest.fixture
def pod(tmp_path):
    """A fake checkout with a state directory it names, plus bystanders that must survive."""
    repo = tmp_path / "work" / "efdi-fake"
    (repo / "scripts").mkdir(parents=True)
    (repo / "compose").mkdir()
    shutil.copy(SCRIPT, repo / "scripts" / "self-destruct.sh")
    state = tmp_path / "var" / "efdi-state"
    (state / "pki").mkdir(parents=True)
    (state / "pki" / "router-ca-key.pem").write_text("PRIVATE KEY MATERIAL\n")
    (state / "zenoh").mkdir()
    (state / "zenoh" / "config.json5").write_text("{}\n")
    (repo / "compose" / ".env").write_text(f"POD_STATE_DIR={state}\nPARTNER_NAMESPACE=x\n")
    bystander = tmp_path / "var" / "other-service"
    bystander.mkdir()
    (bystander / "data.txt").write_text("keep me\n")
    return repo, state, bystander


def run(repo, *args, stdin=None, env=None):
    return subprocess.run(["bash", str(repo / "scripts" / "self-destruct.sh"), "--no-system", "--no-docker", *args],
                          capture_output=True, text=True, stdin=stdin or subprocess.DEVNULL, env={**os.environ, **(env or {})})


def test_dry_run_is_the_default_and_removes_nothing(pod):
    repo, state, _ = pod
    result = run(repo)
    assert result.returncode == 0 and "dry run" in result.stdout and str(state) in result.stdout
    assert (state / "pki" / "router-ca-key.pem").exists() and (repo / "scripts" / "self-destruct.sh").exists()


def test_execute_needs_the_exact_confirmation(pod):
    repo, state, _ = pod
    assert run(repo, "--execute").returncode == 3                               # no terminal, no --confirm
    assert run(repo, "--execute", "--confirm", "yes").returncode == 3           # wrong phrase
    assert (state / "pki" / "router-ca-key.pem").exists()


def test_execute_wipes_the_repo_and_state_leaves_a_readme_and_spares_everything_else(pod):
    repo, state, bystander = pod
    result = run(repo, "--execute", "--confirm", PHRASE)
    assert result.returncode == 0, result.stderr
    assert not state.exists()
    assert sorted(p.name for p in repo.iterdir()) == ["readme.txt"]
    assert (repo / "readme.txt").read_text().strip() in LINES
    assert (bystander / "data.txt").read_text() == "keep me\n"


def test_system_directories_named_in_env_are_never_touched(pod, tmp_path):
    repo, _, _ = pod
    (repo / "compose" / ".env").write_text("POD_STATE_DIR=/usr\nBUNDLE_DIR=/etc\nEFDI_DB_DATA_DIR=/\n")
    result = run(repo)
    assert "skipped (not a safe path): /usr" in result.stdout and "skipped (not a safe path): /etc" in result.stdout
    assert Path("/usr/bin").exists()


def test_a_symlinked_state_directory_loses_the_link_not_the_target(pod, tmp_path):
    repo, state, _ = pod
    outside = tmp_path / "var" / "outside-efdi-data"
    outside.mkdir()
    (outside / "precious.txt").write_text("outside\n")
    link = tmp_path / "var" / "efdi-link"
    link.symlink_to(outside)
    (repo / "compose" / ".env").write_text(f"POD_STATE_DIR={link}\n")
    result = run(repo, "--execute", "--confirm", PHRASE)
    assert result.returncode == 0
    assert not link.exists() and (outside / "precious.txt").exists()


def host(*args, note, stdin=None):
    return subprocess.run(["sh", str(HOST_SCRIPT), "--no-system", "--no-docker", *args], capture_output=True, text=True,
                          stdin=stdin or subprocess.DEVNULL, env={**os.environ, "EFDI_SD_NOTE_DIR": str(note)})


def test_router_host_script_dry_run_confirmation_wipe_and_note(tmp_path):
    target = tmp_path / "mnt" / "efdi-data"
    (target / "certs").mkdir(parents=True)
    (target / "certs" / "key.pem").write_text("PRIVATE\n")
    bystander = tmp_path / "mnt" / "other"
    bystander.mkdir()
    (bystander / "x.txt").write_text("keep\n")
    note = tmp_path / "note"

    dry = host("--path", str(target), note=note)
    assert dry.returncode == 0 and "dry run" in dry.stdout and (target / "certs" / "key.pem").exists()
    assert host("--path", str(target), "--execute", note=note).returncode == 3
    assert host("--path", str(target), "--execute", "--confirm", "nope", note=note).returncode == 3
    assert target.exists()

    done = host("--path", str(target), "--execute", "--confirm", PHRASE, note=note)
    assert done.returncode == 0, done.stderr
    assert not target.exists() and (bystander / "x.txt").exists()
    assert (note / "readme.txt").read_text().strip() in LINES


def test_router_host_script_refuses_system_directories(tmp_path):
    result = host("--path", "/usr", "--path", "/etc", "--path", "/", note=tmp_path)
    assert result.stdout.count("skipped (not a safe path)") == 2 and Path("/usr/bin").exists()      # "/" alone is ignored outright


def test_router_host_script_discard_refuses_what_is_not_a_partition(tmp_path):
    assert host("--discard", str(tmp_path), "--execute", "--confirm", PHRASE, note=tmp_path).returncode == 2
    assert host("--discard", "/dev/null", "--execute", "--confirm", PHRASE, note=tmp_path).returncode == 2
