"""scripts/generate-protobuf.sh runs at every start. A confined service holds the folder it was started with: replacing it for nothing takes its modules away."""
import os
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
