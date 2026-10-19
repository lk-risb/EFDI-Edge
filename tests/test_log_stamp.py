"""compose/sitecustomize.py: a line written to a pipe or file gets a local timestamp, one already dated does not, a terminal is untouched."""

import os
import pathlib
import subprocess
import sys

COMPOSE = pathlib.Path(__file__).resolve().parents[1] / "compose"


def _run(code, **env):
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": str(COMPOSE), **env}).stdout.splitlines()


def test_each_line_is_stamped_once_and_dated_lines_are_left_alone():
    lines = _run("print('a'); print('b', end=''); print(' c'); print('[2026-10-14T10:00:00] d')")
    assert [line.split(" ", 1)[1] for line in lines[:2]] == ["a", "b c"]
    assert lines[0][:4].isdigit() and lines[0][10] == "T" and lines[2] == "[2026-10-14T10:00:00] d"


def test_the_switch_turns_it_off():
    assert _run("print('plain')", EFDI_LOG_STAMP="0") == ["plain"]
