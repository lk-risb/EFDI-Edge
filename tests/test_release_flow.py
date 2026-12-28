"""scripts/_release.sh: choosing and applying the version update.sh moves to, in scratch repositories."""

import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
LIB = ROOT / "scripts" / "_release.sh"


def sh(cwd, script):
    return subprocess.run(["bash", "-c", f". {LIB}\nset -e\n{script}"], cwd=cwd, text=True, capture_output=True)


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, text=True, capture_output=True, check=True).stdout.strip()


@pytest.fixture
def signers(tmp_path):
    """An SSH key, an allowed-signers file naming it, and git set up to sign with it (the way a release manager signs a tag)."""
    key = tmp_path / "key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "t@t", "-f", str(key)], check=True)
    allowed = tmp_path / "allowed_signers"
    allowed.write_text('t@t namespaces="git" ' + (tmp_path / "key.pub").read_text())
    return key, allowed


@pytest.fixture
def repos(tmp_path, signers):
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(work))
    for n in (1, 2, 3):
        (work / "f").write_text(str(n))
        git(work, "add", "f")
        git(work, "commit", "-q", "-m", f"c{n}")
        if n == 2:
            git(work, "-c", "gpg.format=ssh", "-c", f"user.signingkey={signers[0]}.pub", "-c", "gpg.ssh.program=ssh-keygen", "tag", "-s", "v0.2.0", "-m", "v0.2.0")
    git(work, "push", "-q", "origin", "main", "--tags")
    return work


def test_default_target_is_the_upstream_tip_and_a_tag_and_describe(repos, signers):
    git(repos, "reset", "-q", "--hard", "v0.2.0")
    tip = git(repos, "rev-parse", "origin/main")
    assert sh(repos, 'release_target origin/main "" 0 /nope').stdout.strip() == tip
    assert sh(repos, f'release_target origin/main v0.2.0 0 /nope {signers[1]}').stdout.strip() == git(repos, "rev-parse", "v0.2.0^{commit}")
    assert sh(repos, "release_describe").stdout.strip() == "v0.2.0"
    assert "no tag 'v9'" in sh(repos, 'release_target origin/main v9 0 /nope').stderr


def test_a_tag_is_refused_without_a_signers_file_and_there_is_no_way_around_it(repos, signers, tmp_path):
    refused = sh(repos, 'release_target origin/main v0.2.0 0 /nope')
    assert refused.returncode == 1 and "cannot be verified" in refused.stderr
    assert sh(repos, 'EFDI_ALLOW_UNSIGNED=1 release_target origin/main v0.2.0 0 /nope').returncode == 1     # the old switch is gone
    assert sh(repos, f'release_target origin/main v0.2.0 0 /nope {signers[1]}').returncode == 0
    other = tmp_path / "other"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "x@x", "-f", str(other)], check=True)
    stranger = tmp_path / "stranger"
    stranger.write_text('x@x namespaces="git" ' + (tmp_path / "other.pub").read_text())
    assert "not signed by an allowed signer" in sh(repos, f'release_target origin/main v0.2.0 0 /nope {stranger}').stderr
    assert sh(repos, 'release_target origin/main "" 0 /nope').returncode == 0          # the branch tip is not a tag; rollback is not either


def test_move_forward_then_back_and_remember(repos):
    git(repos, "reset", "-q", "--hard", "v0.2.0")
    old = git(repos, "rev-parse", "HEAD")
    tip = git(repos, "rev-parse", "origin/main")
    out = sh(repos, f'release_apply {tip}; release_remember {old} prev; release_target origin/main "" 1 prev')
    assert out.returncode == 0 and out.stdout.strip() == old and git(repos, "rev-parse", "HEAD") == tip
    assert sh(repos, f"release_apply {old}").returncode == 0 and git(repos, "rev-parse", "HEAD") == old     # back to the older version
    assert "no earlier version" in sh(repos, 'release_target origin/main "" 1 missing-file').stderr


def test_what_git_fetched_survives_a_power_cut(repos, monkeypatch):
    """Git leaves tags and links to the system: after a power cut they had 0 bytes and no later fetch worked."""
    assert sh(repos, "git config core.fsync").stdout.strip() == "all"
    ansible = f"export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.extraheader GIT_CONFIG_VALUE_0=token; . {LIB}; "      # it gives its settings the same way
    assert sh(repos, ansible + "git config http.extraheader; git config core.fsync").stdout.split() == ["token", "all"]
    monkeypatch.syspath_prepend(str(ROOT / "compose/control"))
    import edge_release
    monkeypatch.setattr(edge_release, "ROOT", repos)
    assert edge_release.git("config", "core.fsync").stdout.strip() == "all"


def test_a_checkout_that_was_installed_at_a_tag_can_be_updated(repos, tmp_path):
    """`git clone --branch <tag>` and Ansible with a tag leave it on no branch, and an update needs to know what it follows."""
    at_tag = tmp_path / "at-tag"
    git(tmp_path, "clone", "-q", "--branch", "v0.2.0", str(tmp_path / "origin.git"), str(at_tag))
    head = git(at_tag, "rev-parse", "HEAD")
    for _ in range(2):
        done = sh(at_tag, "release_branch")
        assert (done.returncode, done.stdout.strip()) == (0, "main"), done.stderr
    assert git(at_tag, "rev-parse", "HEAD") == head and git(at_tag, "rev-parse", "--abbrev-ref", "main@{upstream}") == "origin/main"
    git(at_tag, "commit", "-q", "--allow-empty", "-m", "own work")
    git(at_tag, "checkout", "-q", "--detach", "HEAD~1")
    refused = sh(at_tag, "release_branch")
    assert refused.returncode == 1 and "exist on no remote" in refused.stderr, "the commit on main would be lost"


def test_moving_back_is_refused_when_local_commits_exist_on_no_remote(repos):
    (repos / "f").write_text("local")
    git(repos, "commit", "-q", "-am", "local only")
    result = sh(repos, f"release_apply {git(repos, 'rev-parse', 'v0.2.0^{commit}')}")
    assert result.returncode == 1 and "exist on no remote" in result.stderr


@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="ssh-keygen needed for signed tags")
def test_an_unsigned_tag_is_refused_when_a_signers_file_is_given(repos, tmp_path):
    key = tmp_path / "k"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    signers = tmp_path / "allowed_signers"
    signers.write_text("t@t " + (tmp_path / "k.pub").read_text())
    git(repos, "config", "gpg.format", "ssh")
    git(repos, "config", "user.signingkey", str(key))
    git(repos, "config", "gpg.ssh.allowedSignersFile", str(signers))
    git(repos, "tag", "-s", "-m", "signed", "v0.3.0")
    assert sh(repos, f'release_target origin/main v0.3.0 0 /nope {signers}').returncode == 0
    refused = sh(repos, f'release_target origin/main v0.2.0 0 /nope {signers}')
    assert refused.returncode == 1 and "not signed" in refused.stderr
    # the signed tag listed under a newer name: the signature is still good, the name is not
    git(repos, "update-ref", "refs/tags/v0.9.0", git(repos, "rev-parse", "refs/tags/v0.3.0"))
    renamed = sh(repos, f'release_target origin/main v0.9.0 0 /nope {signers}')
    assert renamed.returncode == 1 and "under another name" in renamed.stderr


def test_a_rollback_does_not_remember_the_version_it_left():
    """update.sh starts itself again after the move: remembering would make the next pass roll forward, and so on for ever."""
    text = (ROOT / "scripts" / "update.sh").read_text()
    line = next(row for row in text.splitlines() if "release_remember " in row)
    assert line.startswith('[ "$ROLLBACK" = 1 ] || ')


# --- the program shared with other repositories is a submodule, transformer/ ---

@pytest.fixture
def linked(tmp_path, monkeypatch):
    """A host whose first version has the program as a plain folder and whose later ones link it: (work, [plain, link to v1, link to v2], module)."""
    for i, (k, v) in enumerate((("protocol.file.allow", "always"), ("user.name", "t"), ("user.email", "t@t"))):
        monkeypatch.setenv(f"GIT_CONFIG_KEY_{i}", k)
        monkeypatch.setenv(f"GIT_CONFIG_VALUE_{i}", v)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "3")
    module, origin, work = tmp_path / "module", tmp_path / "origin.git", tmp_path / "work"
    git(tmp_path, "init", "-q", "-b", "main", str(module))
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    dev = tmp_path / "dev"
    git(tmp_path, "clone", "-q", str(origin), str(dev))
    (dev / ".gitignore").write_text("__pycache__/\ntransformer/generated/\n")
    (dev / "transformer").mkdir()
    (dev / "transformer" / "main.py").write_text("plain")
    git(dev, "add", "-A")
    git(dev, "commit", "-q", "-m", "plain folder")
    commits = [git(dev, "rev-parse", "HEAD")]
    git(dev, "rm", "-q", "-r", "transformer")
    for n in (1, 2):
        (module / "main.py").write_text(f"module {n}")
        git(module, "add", "-A")
        git(module, "commit", "-q", "-m", f"m{n}")
        if n == 1:
            git(dev, "submodule", "add", "-q", str(module), "transformer")
        else:
            git(dev / "transformer", "pull", "-q")
        git(dev, "add", "-A")
        git(dev, "commit", "-q", "-m", f"link {n}")
        commits.append(git(dev, "rev-parse", "HEAD"))
    git(dev, "push", "-q", "origin", "main")
    git(tmp_path, "clone", "-q", str(origin), str(work))
    git(work, "reset", "-q", "--hard", commits[0])
    (work / "transformer" / "generated").mkdir()
    (work / "transformer" / "generated" / "a_pb2.py").write_text("built here")
    (work / "transformer" / "__pycache__").mkdir()
    (work / "transformer" / "__pycache__" / "main.pyc").write_text("x")
    return work, commits, module


def main_py(work):
    return (work / "transformer" / "main.py").read_text()


def test_an_old_host_moves_from_the_plain_folder_to_the_submodule_and_on(linked):
    work, (_, one, two), _ = linked
    done = sh(work, f"release_apply {one}")
    assert done.returncode == 0, done.stderr
    assert main_py(work) == "module 1"
    assert sh(work, f"release_apply {two}").returncode == 0 and main_py(work) == "module 2"
    assert git(work, "status", "--porcelain", "--untracked-files=no") == ""


def test_the_old_update_script_leaves_an_empty_folder_and_the_new_one_fills_it(linked):
    work, (_, _, two), _ = linked
    git(work, "merge", "-q", "--ff-only", two)                      # all that the version before this one did
    assert not (work / "transformer" / "main.py").exists()
    done = sh(work, f"release_apply {two}")                       # the script starts itself again from the new version and comes here
    assert done.returncode == 0 and main_py(work) == "module 2", done.stderr


def test_back_to_the_plain_folder_and_forward_again(linked):
    work, (plain, _, two), _ = linked
    assert sh(work, f"release_apply {two}").returncode == 0
    back = sh(work, f"release_apply {plain}")
    assert back.returncode == 0 and main_py(work) == "plain", back.stderr
    assert git(work, "status", "--porcelain", "--untracked-files=no") == ""
    assert sh(work, f"release_apply {two}").returncode == 0 and main_py(work) == "module 2"


def test_back_to_an_older_link_needs_no_network(linked):
    work, (_, one, two), module = linked
    assert sh(work, f"release_apply {one}; release_apply {two}").returncode == 0
    module.rename(module.with_name("gone"))
    assert sh(work, f"release_apply {one}").returncode == 0 and main_py(work) == "module 1"


def test_a_program_that_cannot_be_fetched_leaves_the_host_on_its_version(linked):
    work, (plain, one, _), module = linked
    module.rename(module.with_name("gone"))
    failed = sh(work, f"release_apply {one}")
    assert failed.returncode != 0 and "transformer" in failed.stderr
    assert git(work, "rev-parse", "HEAD") == plain and main_py(work) == "plain"
    module.with_name("gone").rename(module)
    assert sh(work, f"release_apply {one}").returncode == 0
    dev = work.with_name("dev")                                     # a third version, made after the last fetch
    git(module, "commit", "-q", "--allow-empty", "-m", "m3")
    git(dev / "transformer", "pull", "-q")
    git(dev, "commit", "-q", "-a", "-m", "link 3")
    git(dev, "push", "-q", "origin", "main")
    git(work, "fetch", "-q", "--no-recurse-submodules")
    module.rename(module.with_name("gone"))
    assert sh(work, "release_apply origin/main").returncode != 0
    assert git(work, "rev-parse", "HEAD") == one and main_py(work) == "module 1"


def test_a_file_someone_left_in_the_old_folder_is_kept(linked):
    work, (_, one, _), _ = linked
    (work / "transformer" / "notes.txt").write_text("mine")
    assert sh(work, f"release_apply {one}").returncode == 0 and main_py(work) == "module 1"
    assert [p.read_text() for p in work.glob("transformer.old-*/notes.txt")] == ["mine"]


def test_an_edited_program_file_is_put_back(linked):
    work, (_, one, _), _ = linked
    sh(work, f"release_apply {one}")
    (work / "transformer" / "main.py").write_text("patched on the host")
    assert sh(work, f"release_apply {one}").returncode == 0 and main_py(work) == "module 1"


def test_an_update_does_not_stash_the_link():
    """After a move whose fetch failed the link differs from the folder. git stash cannot hold that, and the drop after it would end the update."""
    text = (ROOT / "scripts" / "update.sh").read_text(encoding="utf-8")
    assert 'if [ -n "$(git status --porcelain --untracked-files=no --ignore-submodules=all)" ]' in text


def test_a_new_version_is_on_the_disk_before_anything_goes_on(linked, tmp_path, monkeypatch):
    """git leaves the files in memory: a power cut in the next half minute left some of them empty."""
    work, (_, one, two), _ = linked
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/sync").write_text(f'#!/bin/sh\ncat transformer/main.py >> {tmp_path}/synced\n')
    (tmp_path / "bin/sync").chmod(0o755)
    assert sh(work, f"PATH={tmp_path}/bin:$PATH; release_apply {one}").returncode == 0
    assert (tmp_path / "synced").read_text().strip() == main_py(work) == "module 1"
    monkeypatch.syspath_prepend(str(ROOT / "compose/control"))
    import edge_release      # the same for a router that scripts/edge.py installed
    found = []
    monkeypatch.setattr(edge_release, "ROOT", work)
    monkeypatch.setattr(edge_release.os, "sync", lambda: found.append(main_py(work)))
    monkeypatch.setattr(edge_release.os, "fsync", lambda _: found.append("fsync"))
    edge_release.move(two)
    edge_release.put_file(str(tmp_path / "deployed-commit"), two)
    assert found == ["module 2", "fsync"]
