"""Which version a scripts/edge.py router moves to, and the move, without a shell, so it also runs on Windows.

A tag is taken only with an SSH signature of a key in <state>/allowed_signers, under its own name. There is no switch to skip that.
Nothing on the router is thrown away: a checkout with local changes is refused, an update only fast-forwards (`git merge --ff-only`), and going
back checks the earlier commit out (`git checkout --detach`), which git refuses when it would overwrite something.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FETCH_S = 20      # the gateway waits 30 s for the answer to `update`


def put_file(path: str, text: str, mode: int = 0o644) -> None:
    """In one step. Windows refuses the rename while another process reads the old file, so it is tried for a moment."""
    fresh = path + ".new"
    with open(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w", encoding="utf-8", newline="\n") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())      # else a power cut in the next half minute can leave it empty
    for _ in range(40):
        try:
            os.replace(fresh, path)
            return
        except PermissionError:
            time.sleep(0.05)
    os.replace(fresh, path)


def git(*args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", "-c", "core.fsync=all", *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(args, 1, "", type(exc).__name__)


def head() -> str:
    return git("rev-parse", "HEAD").stdout.strip()


def _ancestor(older: str, newer: str) -> bool:
    return git("merge-base", "--is-ancestor", older, newer).returncode == 0


def _can_move(commit: str, back: bool) -> None:
    # A linked transformer/ that stands on another commit is not a change by hand (a move that stopped half way leaves it so); edits inside it are.
    looks = [git("status", "--porcelain", "--untracked-files=no", "--ignore-submodules=all")]
    if (ROOT / ".gitmodules").is_file():
        looks.append(git("submodule", "--quiet", "foreach", "git status --porcelain --untracked-files=no"))
    if any(look.returncode or look.stdout.strip() for look in looks):
        raise ValueError("refused: this checkout has local changes, and nothing is thrown away (see `git status` on the router)")
    if not back and not _ancestor("HEAD", commit):
        raise ValueError("refused: the tag does not continue the version that runs here (an older one is reached with rollback only)")
    if back and not git("for-each-ref", "--count=1", "--contains", "HEAD").stdout.strip():
        raise ValueError("refused: the version that runs here is on no branch or tag, going back would lose it")


def target(tag: str | None, rollback: bool, state: str) -> tuple[str, str]:
    """(commit, what to call it) that an `update` command may move to; ValueError with the reason."""
    if rollback:
        try:
            commit = Path(state, "previous-version").read_text(encoding="utf-8").strip()
        except OSError:
            commit = ""
        if not re.fullmatch(r"[0-9a-f]{40,64}", commit) or git("cat-file", "-e", commit + "^{commit}").returncode:
            raise ValueError("no earlier version is recorded")
        _can_move(commit, back=True)
        return commit, "rollback"
    signers = Path(os.environ.get("EFDI_ALLOWED_SIGNERS") or Path(state, "allowed_signers"))      # the variable: `edge.py update`, as for scripts/update.sh
    fetched = git("fetch", "--quiet", "--tags", "origin", timeout=FETCH_S).returncode == 0
    commit = git("rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{commit}}").stdout.strip()
    if not commit:
        raise ValueError(f"no tag {tag!r}" + ("" if fetched else " here, and the releases could not be fetched"))
    if not signers.is_file() or not signers.read_text(encoding="utf-8").strip():
        raise ValueError(f"tag {tag!r} cannot be checked, so it is not taken as signed: put the keys that may sign releases into {signers}")
    body = git("cat-file", "tag", tag).stdout
    # An SSH signature only: git would check another kind against this user's own key ring instead of the file.
    if "-----BEGIN SSH SIGNATURE-----" not in body or git("-c", f"gpg.ssh.allowedSignersFile={signers}", "verify-tag", tag).returncode:
        raise ValueError(f"tag {tag!r} is not signed by an allowed signer")
    # The signature covers the name inside the tag, not the name the server lists it under: an old version could be offered as a new one.
    if f"\ntag {tag}\n" not in body.split("\n\n", 1)[0] + "\n":
        raise ValueError(f"tag {tag!r} was signed under another name")
    _can_move(commit, back=False)
    return commit, tag


def move(commit: str, back: bool = False) -> None:
    """Put the checkout and the linked transformer/ on `commit`; ValueError when git refuses."""
    _can_move(commit, back)
    done = git("checkout", "-q", "--detach", commit) if back else git("merge", "--ff-only", "-q", commit)
    if done.returncode == 0 and (ROOT / ".gitmodules").is_file():
        done = git("submodule", "--quiet", "sync")
        done = git("submodule", "--quiet", "update", "--init", timeout=300) if done.returncode == 0 else done
    if done.returncode:
        raise ValueError("refused: git did not move the checkout: " + done.stderr.strip()[-300:])
    if hasattr(os, "sync"):      # not on Windows. git leaves the files in memory, and a power cut left some of them empty
        os.sync()


def changed(since: str, *paths: str) -> bool:
    return git("diff", "--quiet", since, "HEAD", "--", *paths).returncode != 0
