"""The shell scripts are ShellCheck-clean."""
import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.mark.skipif(not shutil.which("shellcheck"), reason="needs shellcheck")
def test_shellcheck_has_nothing_to_say():
    scripts = sorted(str(p.relative_to(ROOT)) for folder in ("scripts", "tools", "docker") for p in (ROOT / folder).rglob("*.sh"))
    done = subprocess.run(["shellcheck", "-x", *scripts], capture_output=True, text=True, cwd=ROOT)
    assert len(scripts) > 20 and done.returncode == 0, done.stdout[-3000:]
