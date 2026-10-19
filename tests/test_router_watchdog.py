import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1] / "compose"
sys.path[:0] = [str(ROOT), str(ROOT / "control")]

from router_watchdog import Watchdog  # noqa: E402


def test_restarts_only_after_the_configured_failures_in_a_row():
    dog = Watchdog(fails=3, cooldown_s=100)
    assert [dog.step(False, t) for t in (0, 1)] == [False, False]
    assert dog.step(False, 2) is True


def test_a_good_probe_resets_the_count():
    dog = Watchdog(fails=3, cooldown_s=100)
    dog.step(False, 0); dog.step(False, 1); dog.step(True, 2)
    assert [dog.step(False, t) for t in (3, 4)] == [False, False]


def test_cooldown_blocks_a_second_restart():
    dog = Watchdog(fails=1, cooldown_s=100)
    assert dog.step(False, 0) is True
    assert dog.step(False, 50) is False
    assert dog.step(False, 101) is True
