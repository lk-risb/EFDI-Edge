"""scripts/install-journald-cap.sh: the edge journal drop-in (small RAM and flash)."""
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install-journald-cap.sh"


def run(*args, **env):
    e = dict(os.environ, **env)
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=e)


def test_print_has_the_caps():
    r = run("--print")
    assert r.returncode == 0, r.stderr
    assert "SystemMaxUse=64M" in r.stdout and "RuntimeMaxUse=16M" in r.stdout and "MaxRetentionSec=7day" in r.stdout


def test_settings_override_and_are_validated():
    r = run("--print", EFDI_JOURNAL_MAX="32M", EFDI_JOURNAL_RUNTIME_MAX="8M", EFDI_JOURNAL_KEEP="3day")
    assert "SystemMaxUse=32M" in r.stdout and "RuntimeMaxUse=8M" in r.stdout and "MaxRetentionSec=3day" in r.stdout
    assert run("--print", EFDI_JOURNAL_MAX="64M; rm -rf /").returncode == 2
    assert run("--print", EFDI_JOURNAL_KEEP="forever").returncode == 2


def test_writes_once_and_is_idempotent(tmp_path):
    env = dict(EFDI_JOURNALD_DIR=str(tmp_path / "d"), EFDI_JOURNALD_NO_RESTART="1",
               PATH=f"{tmp_path}:{os.environ['PATH']}")
    sudo = tmp_path / "sudo"  # run "sudo" as the test user
    sudo.write_text('#!/bin/sh\nexec "$@"\n')
    sudo.chmod(0o755)
    r = run(**env)
    assert r.returncode == 0, r.stderr
    f = tmp_path / "d" / "60-efdi-edge.conf"
    assert "SystemMaxUse=64M" in f.read_text()
    assert "already set" in run(**env).stdout
