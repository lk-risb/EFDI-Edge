"""compose/control/log_size.py: a program that writes the same line for weeks must not fill the disk of an edge that nobody visits."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "compose" / "control"))
import log_size  # noqa: E402


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(log_size, "MOST", 1000)


def test_a_log_that_is_too_big_is_cut_while_its_program_goes_on_writing(tmp_path, small):
    log = tmp_path / "relay.log"
    with open(log, "ab", buffering=0) as program:
        program.write(b"old line\n" * 200)
        log_size.trim(tmp_path)
        program.write(b"new line\n")
    assert log.read_bytes() == b"new line\n"
    assert (tmp_path / "relay.log.old").read_bytes() == b"old line\n" * 200


def test_a_small_log_and_a_kept_one_stay(tmp_path, small):
    (tmp_path / "a.log").write_bytes(b"x" * 1000)
    (tmp_path / "b.log.old").write_bytes(b"x" * 5000)
    log_size.trim(tmp_path)
    assert {p.name: p.stat().st_size for p in tmp_path.iterdir()} == {"a.log": 1000, "b.log.old": 5000}


def test_on_a_small_disk_the_limit_is_a_fiftieth_of_it(tmp_path, monkeypatch):
    monkeypatch.setattr(log_size.shutil, "disk_usage", lambda folder: (50_000, 0, 0))
    (tmp_path / "a.log").write_bytes(b"x" * 1001)
    log_size.trim(tmp_path)
    assert (tmp_path / "a.log").stat().st_size == 0


def test_a_full_disk_costs_the_old_lines_and_not_the_cut(tmp_path, small, monkeypatch):
    def full(source, target):
        Path(target).write_bytes(b"half")
        raise OSError("No space left on device")

    monkeypatch.setattr(log_size.shutil, "copyfile", full)
    (tmp_path / "a.log").write_bytes(b"x" * 2000)
    log_size.trim(tmp_path)
    assert [(p.name, p.stat().st_size) for p in tmp_path.iterdir()] == [("a.log", 0)]


def test_no_folder_is_no_fault(tmp_path):
    log_size.trim(tmp_path / "logs")


def test_the_supervisor_cuts_the_logs(tmp_path, small, monkeypatch):
    import supervisor

    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "a.log").write_bytes(b"x" * 2000)
    monkeypatch.setattr(supervisor.ac, "PID_DIR", tmp_path / ".pids")
    monkeypatch.setattr(supervisor, "sweep", lambda *a: None)
    monkeypatch.setattr(sys, "argv", ["supervisor.py", "--once"])
    assert supervisor.main() == 0
    assert (tmp_path / "logs" / "a.log").stat().st_size == 0
