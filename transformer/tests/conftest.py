"""Make the transformer importable and its protobuf bindings present, wherever this folder sits (the transformer repository, or the
transformer/ folder of EFDI-Gateway, EFDI-Edge or EFDI-Allies). The bindings are not committed: a fresh checkout compiles them into
generated/ beside this folder on the first run."""
import importlib
import os
import pathlib
import subprocess
import sys
import tempfile

os.environ.setdefault("EFDI_STATS_DIR", os.path.join(tempfile.gettempdir(), "efdi-test-stats"))      # not the user's own state directory

HERE = pathlib.Path(__file__).resolve().parents[1]          # the transformer/ folder
for _sub in ("generated", "control", "."):
    if str(HERE / _sub) not in sys.path:
        sys.path.insert(0, str(HERE / _sub))


def _generate() -> None:
    vendor = HERE / "protocols" / "vendors" / "sapient"
    own = sorted(str(p.relative_to(HERE)) for p in (HERE / "protocols").rglob("*.proto") if "sapient_msg" not in p.parts)
    vendored = sorted(str(p.relative_to(vendor)) for p in (vendor / "sapient_msg").rglob("*.proto"))
    (HERE / "generated").mkdir(exist_ok=True)
    subprocess.run([sys.executable, "-m", "grpc_tools.protoc", "-I", str(HERE), "-I", str(vendor), "--python_out=" + str(HERE / "generated")]
                   + own + vendored, check=True, cwd=HERE)


def pytest_configure(config):
    if not (HERE / "generated" / "protocols").exists():
        _generate()
        importlib.invalidate_caches()      # the folder was on the path before it existed
