"""compose/requirements.lock must match the requirements files it was compiled from (a forgotten tools/relock.sh fails here)."""

import importlib.util
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("check_lock", ROOT / "tools" / "check-lock.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_lock_is_current():
    assert _load().stale(ROOT) == []


def test_a_bumped_requirement_is_reported(tmp_path):
    mod = _load()
    (tmp_path / "compose").mkdir()
    (tmp_path / "compose" / "requirements.txt").write_text("requests==2.40.0\nFoo_Bar[x]==1.0  # note\n")
    (tmp_path / "compose" / "requirements.lock").write_text(
        "#    uv pip compile --universal --generate-hashes compose/requirements.txt -o compose/requirements.lock\nrequests==2.39.0 \\\n    --hash=sha256:aa\nfoo-bar==1.0 \\\n    --hash=sha256:bb\n")
    problems = mod.stale(tmp_path)
    assert len(problems) == 1 and "requests==2.40.0" in problems[0]


def test_install_helper_prefers_the_lock(tmp_path):
    (tmp_path / "compose").mkdir()
    script = '. {}/scripts/_deps.sh; pip_dep_args "$1" a.txt; echo "${{PIP_DEP_ARGS[@]}}"'.format(ROOT)
    plain = subprocess.run(["bash", "-c", script, "x", str(tmp_path)], capture_output=True, text=True).stdout.strip()
    assert plain == "-r a.txt"
    (tmp_path / "compose" / "requirements.lock").write_text("")
    locked = subprocess.run(["bash", "-c", script, "x", str(tmp_path)], capture_output=True, text=True).stdout.strip()
    assert locked.startswith("--require-hashes -r ") and locked.endswith("requirements.lock")
