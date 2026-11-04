#!/usr/bin/env python3
"""clock_guard.py — last-known time, so a router that cold-boots at 1970 knows its clock is wrong.

A board without a battery-backed clock comes up at 1970 (or at the firmware's date). Every certificate then looks "not yet valid" and the
gateway's signed commands are refused (they must be within 5 minutes of the router's own clock), so the router is cut off until someone sets
the time. The same idea as fake-hwclock: remember the time, never go back.

  record   write the current time to POD_STATE_DIR/last-known-time (only ever forward; atomic)
  check    exit 0 when the clock is not behind max(last known time, build time of this checkout), 3 when it is; prints a JSON line
  restore  like check, but first set the system clock forward to that moment when it is behind (needs the right to set the clock; a container
           without it only warns). Set EFDI_CLOCK_RESTORE=0 to only warn. EFDI_CLOCK_STRICT=1 makes start.sh refuse to start while the clock is still
           behind; the default is to warn and start, because a router with a wrong clock still buffers and forwards what it can.

Restoring puts the clock at the last moment it was known to be right, which is far better than 1970 but still behind real time; NTP or GPS corrects
it afterwards and the gateway still flags a router whose clock is off (fleet state `clock-skew`).
"""

import json
import os
import subprocess
import sys
import tempfile
import time

STATE = os.environ.get("POD_STATE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "state"))
PATH = os.path.join(STATE, "last-known-time")
TOLERANCE_S = 60          # a clock this close to the remembered time is fine (the file is written from the same clock)
RECORD_EVERY_S = 300
MAX_AHEAD_S = int(os.environ.get("EFDI_CLOCK_MAX_AHEAD_DAYS", "730")) * 86400      # a time further ahead of this checkout's commit than this is a typo, not a clock


def read(path: str = PATH) -> int | None:
    try:
        with open(path, encoding="utf-8") as handle:
            value = int(handle.read().strip())
    except (OSError, ValueError):
        return None
    return value if value > 0 else None


def record(now: float | None = None, path: str = PATH) -> bool:
    """Remember `now`; never moves the stored time backwards, so a clock that jumped back cannot erase the evidence. True when written."""
    now = int(time.time() if now is None else now)
    before = read(path)
    if before is not None and now <= before:
        return False
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".last-known-")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(str(now))
        os.replace(tmp, path)
    except OSError:
        return False
    return True


def build_time(root: str | None = None) -> int | None:
    """When this checkout was committed: no router should run with a clock older than the software it runs."""
    root = root or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
    try:
        out = subprocess.run(["git", "log", "-1", "--format=%ct"], cwd=root, capture_output=True, text=True, timeout=10,
                             stdin=subprocess.DEVNULL).stdout.strip()
        return int(out) if out else None
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return None


def sane(value: float, built: int | None) -> bool:
    """False for a time more than MAX_AHEAD_S after the commit time of this checkout: never remembered, never restored (a clock once set to year 2036
    by mistake would otherwise be pushed back into the future on every boot). Unknown build time: nothing to compare, so accepted."""
    return not built or value <= built + MAX_AHEAD_S


def reference(path: str = PATH, built: int | None = None) -> int | None:
    remembered = read(path)
    values = [v for v in (remembered if remembered is not None and sane(remembered, built) else None, built) if v]
    return max(values) if values else None


def check(now: float | None = None, path: str = PATH, built: int | None = None) -> dict:
    """{"ok", "last_known", "reference", "behind_s"}; ok is also true when nothing is remembered yet (a first start has nothing to compare)."""
    now = int(time.time() if now is None else now)
    ref = reference(path, built)
    behind = max(0, ref - now) if ref else 0
    return {"ok": behind <= TOLERANCE_S, "last_known": read(path), "reference": ref, "behind_s": behind}


def set_clock(seconds: int) -> bool:
    try:
        return subprocess.run(["date", "-u", "-s", "@{}".format(seconds)], capture_output=True, timeout=10, stdin=subprocess.DEVNULL).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def restore(path: str = PATH, built: int | None = None, now=time.time, setter=set_clock, allow: bool = True) -> dict:
    result = check(now(), path, built)
    if result["ok"] or not allow or not result["reference"]:
        return {**result, "restored": False}
    if setter(result["reference"]):
        return {**check(now(), path, built), "restored": True}
    return {**result, "restored": False}


def loop(every: int = RECORD_EVERY_S) -> None:
    """For edge-control: keep the remembered time moving while the router runs, but only while the clock is not behind it and not absurdly ahead."""
    built = build_time()
    while True:
        if check(built=built)["ok"] and sane(time.time(), built):
            record()
        time.sleep(every)


def main(argv: list[str]) -> int:
    action = argv[1] if len(argv) > 1 else "check"
    if action == "record":
        record()
        return 0
    built = build_time()
    if action == "restore":
        result = restore(built=built, allow=os.environ.get("EFDI_CLOCK_RESTORE", "1") != "0")
    elif action == "check":
        result = {**check(built=built), "restored": False}
    else:
        print("usage: clock_guard.py record|check|restore", file=sys.stderr)
        return 2
    print(json.dumps(result))
    if result["ok"] and sane(time.time(), built):
        record()
    return 0 if result["ok"] else 3


if __name__ == "__main__":
    sys.exit(main(sys.argv))
