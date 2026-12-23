"""scripts/generate-protobuf.sh runs at every start. A confined service holds the folder it was started with: replacing it for nothing takes its modules away."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytest.importorskip("grpc_tools")


def generate(output):
    subprocess.run(["bash", str(ROOT / "scripts" / "generate-protobuf.sh")], check=True, capture_output=True, env={**os.environ, "EFDI_PROTOC_PYTHON": sys.executable, "EFDI_PROTOBUF_OUTPUT": str(output)})
    return Path(os.readlink(output))


def test_the_same_bindings_stay_where_they_are_and_changed_ones_are_replaced(tmp_path):
    output = tmp_path / "generated"
    first = generate(output)
    try:
        (first / "protocols" / "__pycache__").mkdir()                      # Python writes these while it runs
        assert generate(output) == first and (first / "sapient_msg").is_dir()
        next(first.rglob("*_pb2.py")).write_text("# of an older release\n")
        second = generate(output)
        assert second != first and not first.exists() and "older release" not in "".join(f.read_text() for f in second.rglob("*_pb2.py"))
        first = second
    finally:
        subprocess.run(["find", str(first), "-delete"], check=False)


def test_a_running_build_shows_no_folder_that_is_gone_a_moment_later(tmp_path):
    """Every start and every status check builds. A service that starts beside it (confine.sh) takes each compose/generated* it sees, and one that has
    gone since ends that start with "special device ... does not exist"."""
    compose, tools = tmp_path / "compose", tmp_path / "bin"
    shutil.copytree(ROOT / "compose" / "schemas", compose / "schemas")
    (tmp_path / "transformer").symlink_to(ROOT / "transformer")
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "generate-protobuf.sh", tmp_path / "scripts")
    tools.mkdir()
    for name, real in (("python3", sys.executable), ("mv", shutil.which("mv"))):         # what a service would see at each step
        (tools / name).write_text(f'#!/bin/bash\n(cd "{compose}" && ls -d generated* >> "{tmp_path}/seen" 2>/dev/null)\nexec "{real}" "$@"\n')
        (tools / name).chmod(0o755)
    subprocess.run(["bash", str(tmp_path / "scripts" / "generate-protobuf.sh")], check=True, capture_output=True,
                   env={**os.environ, "EFDI_PROTOC_PYTHON": "python3", "PATH": f"{tools}:{os.environ['PATH']}"})
    seen = set((tmp_path / "seen").read_text().split())
    assert seen and [name for name in seen if not (compose / name).exists()] == []
