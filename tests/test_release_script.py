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


def test_the_release_goes_where_the_repository_pushes(repo, tmp_path):
    """A repository whose public history is on a second remote (`git config remote.pushDefault public`): the tag must not go to `origin`."""
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(tmp_path / "public.git")], check=True)
    for argv in (["remote", "add", "public", str(tmp_path / "public.git")], ["push", "-q", "public", "main"], ["config", "remote.pushDefault", "public"]):
        subprocess.run(["git", *argv], cwd=repo, check=True, capture_output=True)
    done = run(repo, "bash", "tools/release.sh", "--yes")
    tags = {r: subprocess.run(["git", "ls-remote", "--tags", r], cwd=repo, capture_output=True, text=True).stdout for r in ("origin", "public")}
    assert done.returncode == 0 and "v0.1.0" in tags["public"] and not tags["origin"], done.stderr


def test_the_checks_run_with_the_repositorys_own_python(repo):
    """The system's python lacks the libraries; `.venv` is where a developer has them."""
    import os
    fake = repo / ".venv" / "bin" / "python"
    fake.parent.mkdir(parents=True)
    fake.write_text("#!/bin/sh\necho ran > used\necho '1 passed'\n")
    fake.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "RELEASE_TEST_CMD"}
    done = subprocess.run(["bash", "tools/release.sh", "--dry-run"], cwd=repo, text=True, capture_output=True, env=env)
    assert done.returncode == 0 and (repo / "used").exists(), done.stderr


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


def commit_test(repo, body):
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests" / "test_a.py").write_text(body)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "t"], cwd=repo, check=True)
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=repo, check=True, capture_output=True)


def release_with_pytest(repo, **changed):
    import os
    env = {k: v for k, v in os.environ.items() if k not in ("RELEASE_TEST_CMD", "NVG_XSD", "ANSIBLE_PLAYBOOK")}
    env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + "/usr/bin:/bin"
    return subprocess.run(["bash", "tools/release.sh", "--dry-run"], cwd=repo, text=True, capture_output=True, env={**env, **changed})


def test_the_release_names_the_test_that_failed_and_keeps_the_output(repo):
    """One of 4480 tests failed after 15 minutes, and 25 lines of warnings hid which one (29 December 2026)."""
    commit_test(repo, "import warnings\nimport pytest\n\ndef test_the_bad_one():\n    assert 1 == 2\n\n@pytest.mark.parametrize('n', range(40))\ndef test_loud(n):\n    warnings.warn_explicit('noise', UserWarning, f'file{n}.py', n + 1)\n")
    bad = release_with_pytest(repo)
    assert bad.returncode == 1 and "test_a.py::test_the_bad_one" in bad.stderr
    kept = pathlib.Path(bad.stderr.split("all of it: ")[1].split()[0])
    assert "assert 1 == 2" in kept.read_text()
    kept.unlink()


def test_a_shared_file_that_differs_is_said_before_the_tests(repo):
    commit_test(repo, "def test_x():\n    open('ran', 'w').close()\n")
    check = repo / "tools/check-shared.sh"
    check.write_text("echo 'DRIFT EFDI-Edge: tools/release.sh'; exit 1\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "c"], cwd=repo, check=True)
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=repo, check=True, capture_output=True)
    bad = release_with_pytest(repo)
    assert bad.returncode == 1 and "DRIFT EFDI-Edge: tools/release.sh" in bad.stderr and not (repo / "ran").exists(), bad.stderr


@pytest.mark.parametrize("name", ["NVG_XSD", "ANSIBLE_PLAYBOOK"])
def test_what_the_tests_need_is_looked_for_before_they_run(repo, name, tmp_path):
    commit_test(repo, f"import os\n\ndef test_x():\n    open('ran', 'w').close()\n    assert os.path.exists(os.environ['{name}'])\n")
    for wrong in ({}, {name: str(tmp_path / "gone")}):
        missing = release_with_pytest(repo, **wrong)
        assert missing.returncode == 1 and name in missing.stderr and not (repo / "ran").exists(), missing.stderr
    (tmp_path / "there").write_text("x")
    good = release_with_pytest(repo, **{name: str(tmp_path / "there")})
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


# --- the transformer is a submodule: a release takes its newest signed version along, when the tests pass with it ---

FILE_PROTOCOL = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "protocol.file.allow", "GIT_CONFIG_VALUE_0": "always"}


def git(cwd, *argv):
    done = run(cwd, "git", *argv, **FILE_PROTOCOL)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture
def linked(repo, tmp_path):
    """`repo` with transformer/ linked to v0.1.0; `linked.publish(tag)` makes a newer version there."""
    source = tmp_path / "transformer"
    source.mkdir()
    git(source, "init", "-q", "-b", "main")
    for key in ("user.name", "user.email", "gpg.format", "user.signingkey"):
        git(source, "config", key, git(repo, "config", key))

    def publish(tag, *how):
        (source / "version").write_text(tag)
        git(source, "add", "-A")
        git(source, "commit", "-q", "-m", tag)
        git(source, "tag", *(how or ("-s", "-m", tag)), tag)

    publish("v0.1.0")
    git(repo, "submodule", "add", "-q", str(source), "transformer")
    git(repo, "commit", "-q", "-m", "link")
    git(repo, "push", "-q", "origin", "main")
    repo_ = type("Linked", (), {"path": repo, "publish": staticmethod(publish), "version": staticmethod(lambda: (repo / "transformer/version").read_text()),
                                "log": staticmethod(lambda: git(repo, "log", "-1", "--format=%s")), "clean": staticmethod(lambda: git(repo, "status", "--porcelain") == "")})
    return repo_


def release(linked, *argv, **env):
    return run(linked.path, "bash", "tools/release.sh", *argv, **{**FILE_PROTOCOL, **env})


def test_a_release_takes_the_newest_signed_transformer_along(linked):
    linked.publish("v0.9.0")
    linked.publish("v0.10.0")                                 # newer than v0.9.0, though not by spelling
    done = release(linked, "--yes", RELEASE_TEST_CMD="grep -q v0.10.0 transformer/version")        # the tests see the new one
    assert done.returncode == 0, done.stderr
    assert linked.version() == "v0.10.0" and linked.log() == "Transformer v0.10.0" and linked.clean()
    assert git(linked.path, "rev-parse", "v0.1.0^{commit}") == git(linked.path, "rev-parse", "origin/main")


def test_nothing_newer_moves_nothing(linked):
    done = release(linked, "--yes")
    assert done.returncode == 0 and linked.log() == "link", done.stderr


@pytest.mark.parametrize("argv,env", [(("--yes",), {"RELEASE_TEST_CMD": "false"}), (("--dry-run",), {}), ((), {})])
def test_failed_checks_a_dry_run_and_a_no_leave_the_link_where_it_was(linked, argv, env):
    linked.publish("v0.2.0")
    done = release(linked, *argv, **env)
    assert linked.version() == "v0.1.0" and linked.log() == "link" and linked.clean(), done.stdout + done.stderr
    assert not git(linked.path, "tag")


def test_a_version_not_signed_by_the_release_key_is_refused(linked, tmp_path):
    linked.publish("v0.2.0", "-a", "-m", "unsigned")
    done = release(linked, "--yes")
    assert done.returncode == 1 and "v0.2.0" in done.stderr and "signed" in done.stderr
    assert linked.version() == "v0.1.0" and linked.clean() and not git(linked.path, "tag")


def test_a_link_past_the_newest_version_is_refused(linked):
    """Else the release would take the transformer back to older code."""
    sub = linked.path / "transformer"
    (sub / "version").write_text("unreleased")
    git(sub, "-c", "user.name=t", "-c", "user.email=me@x", "commit", "-qam", "work")
    git(linked.path, "commit", "-qam", "newer link")
    done = release(linked, "--yes")
    assert done.returncode == 1 and "release the transformer first" in done.stderr and linked.version() == "unreleased"


def github(repo, tmp_path, code=0):
    """The work copy as one of GitHub, and a stand-in for `gh` that writes down how it was called."""
    origin = subprocess.run(["git", "config", "remote.origin.url"], cwd=repo, capture_output=True, text=True).stdout.strip()
    for k, v in (("remote.origin.url", "https://github.com/xx/demo.git"), (f"url.{origin}.insteadOf", "https://github.com/xx/demo.git")):
        subprocess.run(["git", "config", k, v], cwd=repo, check=True)
    (tmp_path / "bin").mkdir()
    gh = tmp_path / "bin" / "gh"
    gh.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >> {tmp_path}/gh-calls\nexit {code}\n')
    gh.chmod(0o755)
    import os
    return {"PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}"}


def test_the_tag_gets_a_release_page_on_github(repo, tmp_path):
    env = github(repo, tmp_path)
    done = run(repo, "bash", "tools/release.sh", "--yes", **env)
    assert done.returncode == 0, done.stderr
    call = (tmp_path / "gh-calls").read_text()
    assert call.startswith("release\ncreate\nv0.1.0\n--repo\nxx/demo\n--verify-tag\n") and "- c1" in call


def test_the_release_page_lists_only_what_is_new(repo, tmp_path):
    env = github(repo, tmp_path)
    run(repo, "bash", "tools/release.sh", "--yes", **env)
    (tmp_path / "gh-calls").unlink()
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "c2"], cwd=repo, check=True)
    run(repo, "bash", "tools/release.sh", "--yes", **env)
    call = (tmp_path / "gh-calls").read_text()
    assert "- c2" in call and "- c1" not in call


def test_no_page_where_a_workflow_makes_it_or_the_remote_is_not_github(repo, tmp_path):
    env = github(repo, tmp_path)
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "release.yml").write_text("on:\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "w"], cwd=repo, check=True)
    assert run(repo, "bash", "tools/release.sh", "--yes", **env).returncode == 0
    assert not (tmp_path / "gh-calls").exists()


def test_a_failed_page_does_not_undo_the_tag_and_says_what_to_run(repo, tmp_path):
    env = github(repo, tmp_path, code=1)
    done = run(repo, "bash", "tools/release.sh", "--yes", **env)
    assert done.returncode == 0 and "v0.1.0 signed and pushed" in done.stdout
    assert "gh release create v0.1.0 --repo xx/demo" in done.stderr
