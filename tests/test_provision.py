"""provision/: the first-boot seed and the unattended installer render what they promise and refuse what they should."""
import base64
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "provision" / "make-seed.sh"
INST = ROOT / "provision" / "make-installer.sh"
PUB = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItestkeytestkeytestkeytestkeytestkeytestkey1 operator@test"
needs_iso_tools = pytest.mark.skipif(shutil.which("xorriso") is None, reason="xorriso is not installed")


def run(script, *args, cwd):
    return subprocess.run([str(script), *args], cwd=cwd, capture_output=True, text=True)


@pytest.fixture
def files(tmp_path):
    (tmp_path / "op.pub").write_text(PUB + "\n")
    (tmp_path / "nb.key").write_text("ONE-TIME-KEY-1234\n")
    return tmp_path


def read_iso_file(iso, name, tmp_path):
    dest = tmp_path / ("x-" + name.strip("/").replace("/", "_"))
    subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract", name, str(dest)], capture_output=True, check=True)
    return dest.read_text()


@needs_iso_tools
def test_seed_has_user_key_hostname_and_no_password_login(files):
    r = run(SEED, "--hostname", "edge-a", "--ssh-key", "op.pub", "--out", "seed.iso", cwd=files)
    assert r.returncode == 0, r.stderr
    data = read_iso_file(files / "seed.iso", "/user-data", files)
    assert "hostname: edge-a" in data and PUB in data
    assert "ssh_pwauth: false" in data and "NOPASSWD" in data
    assert not re.search(r"@[A-Z_]+@", data), "an unreplaced placeholder is left"


@needs_iso_tools
def test_seed_carries_a_setup_key_only_when_given(files):
    run(SEED, "--hostname", "edge-a", "--ssh-key", "op.pub", "--out", "plain.iso", cwd=files)
    assert "ONE-TIME-KEY" not in read_iso_file(files / "plain.iso", "/user-data", files)
    r = run(SEED, "--hostname", "edge-a", "--ssh-key", "op.pub", "--netbird-key-file", "nb.key", "--out", "key.iso", cwd=files)
    assert r.returncode == 0 and "secret" in r.stdout
    assert "ONE-TIME-KEY-1234" in read_iso_file(files / "key.iso", "/user-data", files)


@pytest.mark.parametrize("args", [
    ["--hostname", "bad host", "--ssh-key", "op.pub"],
    ["--hostname", "edge-a", "--ssh-key", "missing.pub"],
    ["--hostname", "edge-a", "--ssh-key", "op.pub", "--ip", "10.0.0.5/24"],
    ["--hostname", "edge-a", "--ssh-key", "op.pub", "--netbird-url", "http://plain.example"],
])
def test_seed_refuses_bad_input(files, args):
    r = run(SEED, *args, cwd=files)
    assert r.returncode == 2


def test_installer_requires_the_disk_and_a_real_iso(files):
    (files / "fake.iso").write_text("not an iso")
    base = ["--iso", "fake.iso", "--hostname", "edge-a", "--ssh-key", "op.pub"]
    assert run(INST, *base, cwd=files).returncode == 2  # no --disk
    assert "required" in run(INST, *base, cwd=files).stderr
    assert run(INST, *base, "--disk", "sda", cwd=files).returncode == 2  # not a /dev path
    assert run(INST, *base, "--disk", "/dev/sda", cwd=files).returncode == 2  # not a Debian netinst


def test_installer_preseed_renders_disk_key_and_join_script(files, monkeypatch):
    """Render only the preseed (the ISO step needs a real netinst ISO): run the embedded renderer through the script's own python block."""
    text = INST.read_text()
    block = text.split("python3 - ")[1].split("<<'PY'\n")[1].split("\nPY\n")[0]
    out = files / "preseed.cfg"
    r = subprocess.run(["python3", "-", str(ROOT / "provision"), str(out), "/dev/nvme0n1", "edge-a", PUB, "Europe/Vilnius", "https://nb.example", str(files / "nb.key"), "10.0.0.5/24", "10.0.0.1", "10.0.0.1"],
                       input=block, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    cfg = out.read_text()
    assert "partman-auto/method string lvm" in cfg and "new_vg_name string edge-a-vg" in cfg and "tasksel/first multiselect ssh-server, standard" in cfg
    assert "disable_ipv6 = 1" in cfg and "Unattended-Upgrade \"0\"" in cfg
    assert "partman-auto/disk string /dev/nvme0n1" in cfg and "passwd/root-login boolean false" in cfg
    assert "netcfg/get_ipaddress string 10.0.0.5" in cfg and "netcfg/get_netmask string 255.255.255.0" in cfg
    assert PUB in cfg and "ONE-TIME-KEY-1234" in cfg
    assert not re.search(r"@[A-Z_]+@", cfg), "an unreplaced placeholder is left"
    joined = base64.b64decode(re.search(r"echo '([A-Za-z0-9+/=]{100,})' \| base64 -d > /target/usr/local/sbin/efdi-join-mesh.sh", cfg).group(1)).decode()
    assert "\n\n" not in cfg.split("late_command string", 1)[1], "a blank line would cut the late_command"
    assert "https://nb.example" in joined and 'hostname "edge-a"' in joined and "timeout 120 netbird up" in joined
