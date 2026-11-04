"""Last-known time: a router that cold-boots at 1970 notices, is put forward when it may, and the remembered time never goes back."""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "compose" / "control"))
import clock_guard as cg  # noqa: E402

NOW = 1_800_000_000


def test_record_only_moves_forward_and_survives_a_missing_file(tmp_path):
    path = str(tmp_path / "state" / "last-known-time")
    assert cg.read(path) is None
    assert cg.record(NOW, path) and cg.read(path) == NOW
    assert not cg.record(NOW - 5000, path) and cg.read(path) == NOW            # a clock that jumped back cannot erase the evidence
    assert cg.record(NOW + 10, path) and cg.read(path) == NOW + 10


def test_check_first_start_nothing_remembered_is_not_a_fault(tmp_path):
    assert cg.check(NOW, str(tmp_path / "none"))["ok"] is True


def test_check_flags_a_1970_boot_against_remembered_time_and_against_build_time(tmp_path):
    path = str(tmp_path / "t")
    cg.record(NOW, path)
    cold = cg.check(100, path)
    assert cold["ok"] is False and cold["behind_s"] == NOW - 100 and cold["last_known"] == NOW
    assert cg.check(NOW - 30, path)["ok"] is True                              # within tolerance
    fresh_disk = str(tmp_path / "empty")
    assert cg.check(100, fresh_disk, built=NOW)["ok"] is False                 # nothing remembered, but older than the software
    assert cg.check(NOW + 5, fresh_disk, built=NOW)["ok"] is True


def test_restore_sets_the_clock_forward_only_when_behind_and_allowed(tmp_path):
    path = str(tmp_path / "t")
    cg.record(NOW, path)
    clock = {"now": 100}
    def setter(seconds):
        clock["now"] = seconds
        return True
    result = cg.restore(path, now=lambda: clock["now"], setter=setter)
    assert result["restored"] is True and result["ok"] is True and clock["now"] == NOW
    clock["now"] = 100
    assert cg.restore(path, now=lambda: clock["now"], setter=setter, allow=False) == {**cg.check(100, path), "restored": False}
    assert clock["now"] == 100                                                  # EFDI_CLOCK_RESTORE=0: warn only
    assert cg.restore(path, now=lambda: 100, setter=lambda s: False)["restored"] is False      # no right to set the clock: still reported behind
    assert cg.restore(path, now=lambda: NOW, setter=lambda s: 1 / 0)["restored"] is False      # nothing to do when it is right


def test_main_exit_codes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cg, "PATH", str(tmp_path / "t"))
    monkeypatch.setattr(cg, "build_time", lambda root=None: None)
    monkeypatch.setattr(cg.time, "time", lambda: float(NOW))
    monkeypatch.setattr(cg, "check", lambda now=None, path=None, built=None: {"ok": False, "last_known": 1, "reference": 2, "behind_s": 99})
    assert cg.main(["clock_guard.py", "check"]) == 3
    assert cg.main(["clock_guard.py", "bogus"]) == 2


def test_a_time_far_ahead_of_the_software_is_a_typo_and_is_never_trusted(tmp_path):
    path = str(tmp_path / "t")
    built = NOW
    typo = NOW + 10 * 365 * 86400
    cg.record(typo, path)                                                       # an earlier build, or a hand-edited file, left a future time
    assert cg.reference(path, built) == built                                   # ignored: only the build time counts
    assert cg.check(NOW + 5, path, built)["ok"] is True                         # a corrected clock is not "behind" a typo
    assert cg.sane(NOW + 400 * 86400, built) and not cg.sane(typo, built)
    assert cg.sane(typo, None)                                                  # unknown build time: nothing to compare
