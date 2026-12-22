"""tools/release.sh: refuses a dirty tree, a wrong branch and a missing key; makes v0.1.0, then the next version, as a signed tag that verifies."""
import pathlib
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(shutil.which("ssh-keygen") is None or shutil.which("git") is None, reason="needs git and ssh-keygen")


def run(cwd, *argv, **env):
    import os
    return subprocess.run(argv, cwd=cwd, text=True, capture_output=True, env={**os.environ, "RELEASE_TEST_CMD": "true", **env})


@pytest.fixture
def repo(tmp_path):
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True, capture_output=True)
    (work / "tools").mkdir()
    shutil.copy(ROOT / "tools" / "release.sh", work / "tools" / "release.sh")
    key = tmp_path / "key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "me@x", "-f", str(key)], check=True)
    for k, v in (("user.name", "t"), ("user.email", "me@x"), ("gpg.format", "ssh"), ("user.signingkey", f"{key}.pub")):
        subprocess.run(["git", "config", k, v], cwd=work, check=True)
    subprocess.run(["git", "add", "-A"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "c1"], cwd=work, check=True)
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=work, check=True, capture_output=True)
    return work


def test_first_release_is_v0_1_0_signed_and_pushed_then_patch_bumps(repo):
    first = run(repo, "bash", "tools/release.sh", "--yes")
    assert first.returncode == 0 and "v0.1.0 signed and pushed" in first.stdout and 'namespaces="git" ssh-ed25519' in first.stdout
    assert subprocess.run(["git", "ls-remote", "--tags", "origin", "v0.1.0"], cwd=repo, capture_output=True, text=True).stdout
    (repo / "f").write_text("x")
    subprocess.run(["git", "add", "f"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "c2"], cwd=repo, check=True)
    assert "v0.1.1 signed and pushed" in run(repo, "bash", "tools/release.sh", "--yes").stdout
    (repo / "g").write_text("x")
    subprocess.run(["git", "add", "g"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "c3"], cwd=repo, check=True)
    assert "v0.2.0 signed and pushed" in run(repo, "bash", "tools/release.sh", "minor", "--yes").stdout


def test_refusals_and_dry_run(repo):
    (repo / "tools" / "release.sh").write_text((repo / "tools" / "release.sh").read_text() + "\n# edit\n")
    assert "uncommitted changes" in run(repo, "bash", "tools/release.sh", "--yes").stderr
    subprocess.run(["git", "checkout", "-q", "--", "tools/release.sh"], cwd=repo, check=True)
    assert "no SSH signing key" in run(repo, "env", "GIT_CONFIG_COUNT=1", "GIT_CONFIG_KEY_0=user.signingkey", "GIT_CONFIG_VALUE_0=", "bash", "tools/release.sh", "--yes").stderr
    subprocess.run(["git", "checkout", "-q", "-b", "side"], cwd=repo, check=True)
    assert "not on main" in run(repo, "bash", "tools/release.sh", "--yes").stderr
    subprocess.run(["git", "checkout", "-q", "main"], cwd=repo, check=True)
    dry = run(repo, "bash", "tools/release.sh", "--dry-run")
    assert dry.returncode == 0 and "dry run" in dry.stdout
    assert not subprocess.run(["git", "tag"], cwd=repo, capture_output=True, text=True).stdout.strip()


def test_failing_tests_stop_the_release(repo):
    result = run(repo, "bash", "tools/release.sh", "--yes", RELEASE_TEST_CMD="false")
    assert result.returncode == 1 and "tests failed" in result.stderr


def test_a_skipped_test_refuses_the_tag_and_a_clean_run_passes(repo):
    import os
    (repo / "tests").mkdir()
    (repo / "tests" / "test_a.py").write_text("import pytest\n\n@pytest.mark.skip(reason='needs docker')\ndef test_x():\n    pass\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "t"], cwd=repo, check=True)
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=repo, check=True, capture_output=True)
    env = {k: v for k, v in os.environ.items() if k != "RELEASE_TEST_CMD"}
    # release.sh runs `python3 -m pytest` in this throwaway repo, which has no venv: put the interpreter running these tests first,
    # so `python3` has pytest on every host (the gateway's system python3 has none, and the test failed there on 2026-11-30).
    env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + env.get("PATH", "")
    bad =subprocess.run(["bash", "tools/release.sh", "--yes"], cwd=repo, text=True, capture_output=True, env=env)
    assert bad.returncode != 0 and "skipped" in bad.stderr and "needs docker" in bad.stderr
    (repo / "tests" / "test_a.py").write_text("def test_x():\n    pass\n")
    subprocess.run(["git", "commit", "-qam", "t2"], cwd=repo, check=True)
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=repo, check=True, capture_output=True)
    good = subprocess.run(["bash", "tools/release.sh", "--yes"], cwd=repo, text=True, capture_output=True, env=env)
    assert good.returncode == 0, good.stderr


@pytest.mark.parametrize("body, marker", [
    ("echo own-check-ran; exit 1", "own-check-ran"),
    ("echo '1 skipped in 0.1s'", "1 skipped"),
    ("echo 'proxmox: skipped, no key x'", "proxmox: skipped"),
    ("echo own-check-ran", None),
])
def test_a_repos_own_release_test_sh_replaces_the_default_checks(repo, body, marker):
    import os
    script = repo / "tools" / "release-test.sh"
    script.write_text("#!/bin/sh\n" + body + "\n")
    script.chmod(0o755)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "t"], cwd=repo, check=True)
    env = {k: v for k, v in os.environ.items() if k != "RELEASE_TEST_CMD"}
    result = subprocess.run(["bash", "tools/release.sh", "--yes"], cwd=repo, text=True, capture_output=True, env=env)
    tags = subprocess.run(["git", "tag"], cwd=repo, capture_output=True, text=True).stdout.strip()
    if marker is None:
        assert result.returncode == 0 and tags == "v0.1.0", result.stderr
    else:
        assert result.returncode == 1 and marker in result.stderr and not tags, result.stderr
