"""scripts/_netbird.sh nb_join with stub `netbird`, `ip` and `sudo` (shared with EFDI-Edge; imports only the standard library)."""
import os
import pathlib
import re
import subprocess
import textwrap

ROOT = pathlib.Path(__file__).resolve().parents[1]


def run(tmp_path, *, connected_as=None, up_ok=True, name="gw-edge", key="KEY"):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    state = tmp_path / "state"
    calls = tmp_path / "calls"
    if connected_as:
        state.write_text(connected_as)
    (bin_ / "sudo").write_text('#!/bin/bash\nexec "$@"\n')
    (bin_ / "ip").write_text(f'#!/bin/bash\n[ -s {state} ] && echo "5: wt0 inet 100.64.0.9/16 scope global wt0"\nexit 0\n')
    (bin_ / "netbird").write_text(textwrap.dedent(f'''\
        #!/bin/bash
        echo "$@" >> {calls}
        if [ "$1" = up ]; then
            {'echo up-failed >&2; exit 1' if not up_ok else ''}
            while [ $# -gt 0 ]; do [ "$1" = --hostname ] && echo "$2" > {state}; shift; done
        elif [ "$1" = status ]; then
            [ -s {state} ] && printf 'Management: Connected\\nFQDN: %s.netbird.cloud\\n' "$(cat {state})"
        fi
        exit 0
        '''))
    for f in bin_.iterdir():
        f.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "NETBIRD_SETUP_KEY": key, "NB_WAIT_S": "0", "NB_WAIT_TRIES": "2"}
    r = subprocess.run(["bash", "-c", f'. {ROOT}/scripts/_netbird.sh; nb_join {name}'], capture_output=True, text=True, env=env, timeout=30)
    return r, (calls.read_text() if calls.exists() else "")


def test_fresh_machine_joins_under_its_name(tmp_path):
    r, calls = run(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "--hostname gw-edge" in calls and "--setup-key-file " in calls
    assert "KEY" not in calls                         # never on the command line (/proc/<pid>/cmdline is readable by any user)
    assert "KEY" not in r.stdout + r.stderr          # the setup key is never printed
    key_file = calls.split("--setup-key-file ", 1)[1].split()[0]
    assert not os.path.exists(key_file)               # the private key file is gone after the join


def test_already_connected_under_the_right_name_is_left_alone(tmp_path):
    r, calls = run(tmp_path, connected_as="gw-edge")
    assert r.returncode == 0 and "up" not in calls.split()


def test_connected_under_another_name_is_not_touched(tmp_path):
    r, calls = run(tmp_path, connected_as="old-name")
    assert r.returncode == 1 and "up" not in calls.split()
    assert "config.json" in r.stderr                  # says how to reset it


def test_failed_join_fails_the_step(tmp_path):
    r, _ = run(tmp_path, up_ok=False)
    assert r.returncode == 1 and "join failed" in r.stderr


def test_missing_setup_key_fails_before_any_join(tmp_path):
    r, calls = run(tmp_path, key="")
    assert r.returncode == 1 and "up" not in calls.split()


def test_an_unknown_package_key_installs_nothing(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    calls = tmp_path / "calls"
    (bin_ / "curl").write_text('#!/bin/bash\nwhile [ $# -gt 0 ]; do [ "$1" = -o ] && echo "another key" > "$2"; shift; done\n')
    (bin_ / "sudo").write_text(f'#!/bin/bash\necho "$@" >> {calls}\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    path = f"{bin_}:/usr/bin:/bin"
    if subprocess.run(["bash", "-c", "command -v netbird"], env={"PATH": path}, capture_output=True).returncode == 0:
        path = str(bin_) + ":" + str(_tools(tmp_path))
    r = subprocess.run(["bash", "-c", f'. {ROOT}/scripts/_netbird.sh; PKG_MGR=apt nb_install'], capture_output=True, text=True, env={"PATH": path}, timeout=30)
    assert r.returncode == 1 and "nothing was installed" in r.stderr and not calls.exists()


def _tools(tmp_path):
    """The few real programs the function uses, for a machine that has netbird itself in /usr/bin."""
    import shutil
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("bash", "mktemp", "sha256sum", "rm"):
        (tools / name).symlink_to(shutil.which(name))
    return tools


def test_nothing_installs_netbird_without_the_key_we_know():
    """A key taken as served, or a script piped into a shell, lets whoever answers for the package site run code as root here."""
    pin = re.search(r"NB_KEY_SHA256=([0-9a-f]{64})", (ROOT / "scripts" / "_netbird.sh").read_text()).group(1)
    names = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-co", "--exclude-standard", "*.sh", "*.yml", "*.md"], capture_output=True, text=True).stdout.split("\n")
    bad = []
    for name in filter(None, names):
        if name == "docs/COMMIT_MSG.txt" or not (ROOT / name).is_file():
            continue
        text = (ROOT / name).read_text(errors="replace")
        if re.search(r"pkgs\.netbird\.io/install\.sh[^\n]*\|", text) or ("pkgs.netbird.io/debian/public.key" in text and pin not in text):
            bad.append(name)
    assert bad == []
