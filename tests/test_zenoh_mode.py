"""scripts/_zenoh.sh: does the router run in Docker or as the plain program?"""
import pathlib
import subprocess

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "_zenoh.sh"


@pytest.mark.parametrize("docker, program, said, mode", [
    (True, False, "", "docker"),
    (False, True, "", "native"),                # the pod on a Teltonika router
    (False, False, "", "docker"),               # a clean Debian machine: scripts/install.sh installs Docker only in this mode
    (True, True, "", "docker"),
    (True, True, "native", "native"),
])
def test_where_the_router_runs(tmp_path, docker, program, said, mode):
    for name, there in (("docker", docker), ("zenohd", program)):
        if there:
            (tmp_path / name).write_text("#!/bin/sh\n")
            (tmp_path / name).chmod(0o755)
    done = subprocess.run(["/bin/bash", "-c", f". '{SCRIPT}'; zenoh_mode"], capture_output=True, text=True,
                          env={"PATH": str(tmp_path), "EFDI_ZENOHD": str(tmp_path / "zenohd"), "EFDI_ZENOH_MODE": said})
    assert done.stdout.strip() == mode, done.stderr
