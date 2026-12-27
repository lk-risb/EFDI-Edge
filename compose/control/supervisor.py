#!/usr/bin/env python3
"""supervisor.py — restart the services that died on their own.

Watches the host-managed services and brings back the ones that crashed. It
deliberately does NOT re-run anything that was stopped on purpose, so it can be
left running alongside stop.sh and the admin web UI without fighting either.

The distinction it keys off already exists in admin_control._service_status():

  crashed  pidfile present, process gone   -> the service died; restart it
  stopped  no pidfile                      -> stop.sh / the UI removed it; leave it
  running  pidfile present, process alive  -> nothing to do

stop.sh deletes the pidfile as part of stopping, which is what makes a clean
stop indistinguishable from "never started" and distinguishable from a crash.
Restarting on "stopped" would mean a `./stop.sh all` immediately came back up.
Use --start-stopped only for a boot-time sweep, where that is the intent.

The Zenoh router (its container restarts by itself), the control agent and this
program are excluded: restarting the agent from underneath the web UI would drop
the connection the request arrived on.

Run:
    venv/bin/python3 compose/control/supervisor.py                  # crash recovery, every 15s
    venv/bin/python3 compose/control/supervisor.py --once           # single pass, for cron
    venv/bin/python3 compose/control/supervisor.py --start-stopped   # also start selected-but-down
    venv/bin/python3 compose/control/supervisor.py --dry-run -v      # report, change nothing
    venv/bin/python3 compose/control/supervisor.py --check           # name what should run and does not; exit 1 when there is any
"""
import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import admin_control as ac
import log_size

# A service that has just been restarted is given this long to prove it can
# stay up. Dying sooner counts as a failed attempt and widens the backoff,
# which is what stops a misconfigured service from being restarted forever.
STABLE_AFTER_S = 60.0

# Backoff after consecutive failed restarts: 15s, 30s, 60s ... capped. Without
# it, a service that exits instantly (missing credentials, port already bound)
# would be respawned every tick and bury its own error in the log.
BACKOFF_BASE_S = 15.0
BACKOFF_MAX_S = 600.0

_WAIT_S = 8.0                               # how long a started service may take to show up

NOT_SUPERVISED = frozenset({"zenoh", "admin-control", "supervisor"})


def supervisable() -> list[str]:
    """Service names this tool is willing to restart."""
    return sorted(set(ac.SERVICE_NAMES) - NOT_SUPERVISED)


def missing() -> list[str]:
    """What should run and does not: died, runs without one of its parts, or is selected and never started. A service that is not set up is no fault."""
    selected = set(ac._selected())
    found = []
    for name in sorted(set(ac.SERVICE_NAMES) - {"zenoh"}):
        status = ac._service_status(name)
        if status["status"] in ("crashed", "degraded") or (status["status"] == "stopped" and name in selected):
            parts = ", ".join((status.get("details") or {}).get("down", []))
            found.append(f"{name}: {status['status']}" + (f" ({parts})" if parts else ""))
    return found


def _backoff(failures: int) -> float:
    return min(BACKOFF_BASE_S * (2 ** max(0, failures - 1)), BACKOFF_MAX_S)


def _healthy(status: dict) -> bool:
    """Running with every part: the ASTERIX bundle reads "degraded" while one of its receivers is gone."""
    return status["running"] and status["status"] != "degraded"


def _parent(pid: int) -> int:
    try:
        return int(Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def _has_direction(argv: list[str], wanted: str) -> bool:
    for i, arg in enumerate(argv):
        if arg == "--direction" and i + 1 < len(argv):
            return argv[i + 1] == wanted
        if arg.startswith("--direction="):
            return arg.split("=", 1)[1] == wanted
    return False


def orphan_pids(name: str) -> list[int]:
    """PIDs running this service's script that its pidfile does not account for.

    A pidfile can go stale while the process it named is still alive — a crashed
    launcher, a hand-started run, a pidfile overwritten by a second start. The
    status probe only validates the PID it was given, so it reports "crashed"
    and a restart would add a SECOND copy. That is actively harmful for the C2
    layers: two tak_layer instances open two TLS sessions with the same client
    certificate, and TAK Server drops one session per new one, so the pair
    reconnect-loop against each other indefinitely.
    """
    source = ac.SERVICE_SOURCES.get(name, "")
    if not source.endswith(".py"):
        return []
    program = os.path.realpath(ac.ROOT / "compose" / source)      # real paths: a moved install is still reached through its old name
    known = None
    try:
        known = int((ac.PID_DIR / f"{name}.pid").read_text().strip())
    except (OSError, ValueError):
        pass
    # A PID another pid file names belongs to that process (start.sh's pid_claimed_by_other): the per-row AARTOS and TAK
    # processes (ep-*.pid) run the same scripts as aartos-raw and tak_layer and must never be adopted as them.
    claimed = set()
    for other in ac.PID_DIR.glob("*.pid") if ac.PID_DIR.exists() else []:
        if other.name != f"{name}.pid":
            try:
                claimed.add(int(other.read_text().strip()))
            except (OSError, ValueError):
                pass
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == known or pid == os.getpid() or pid in claimed:
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        # Split on the real NUL separators rather than substring-matching the
        # flattened string. A shell invoked as `bash -c '<whole script>'` carries
        # that entire script as ONE argv element, so any script mentioning both
        # "python" and this path would otherwise look like a running instance —
        # and get "adopted", or worse, killed as a stray.
        argv = [part.decode("utf-8", "replace") for part in raw.split(b"\x00") if part]
        if len(argv) < 2:
            continue
        if not Path(argv[0]).name.startswith("python"):
            continue
        if not any(arg == source or os.path.realpath(arg) == program for arg in argv[1:]):
            continue                        # another program, or the same one of another checkout
        if source.endswith("transformer/main.py") and name not in argv:
            continue                        # one program for every translator: the route tells them apart
        if _parent(pid) in claimed:
            continue                        # another service started it for itself (the relay's translators of a peer)
        wanted = getattr(ac, "SERVICE_DIRECTION", {}).get(name)
        if wanted and not _has_direction(argv, wanted):
            continue                        # the other direction of the same script is its own service
        found.append(pid)
    return found


def _wait_running(name: str) -> bool:
    """Poll until the service reports running, or the grace period expires.

    start.sh backgrounds a subshell that only then exec()s the interpreter, and
    writes the pidfile before that exec has happened. Probing the instant the
    script returns therefore reads a /proc entry that is still the shell, and
    the cmdline check correctly says "that is not the service" — a healthy
    start looks like an immediate failure. Give the exec a moment to land.
    """
    deadline = time.time() + _WAIT_S
    while True:
        if _healthy(ac._service_status(name)):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.5)


def log(message: str) -> None:
    print("[{}] {}".format(time.strftime("%Y-%m-%dT%H:%M:%S"), message), flush=True)


def sweep(state: dict, start_stopped: bool, dry_run: bool, verbose: bool) -> None:
    selected = set(ac._selected())
    now = time.time()

    for name in supervisable():
        status = ac._service_status(name)
        entry = state.setdefault(name, {"failures": 0, "next_attempt": 0.0, "started_at": 0.0})

        if _healthy(status):
            # Survived the probation window, so the last restart worked and the
            # backoff must be cleared — otherwise a service that crashes once a
            # day would inherit an ever-growing delay.
            if entry["failures"] and entry["started_at"] and now - entry["started_at"] >= STABLE_AFTER_S:
                log("{} stable again, clearing backoff".format(name))
                entry["failures"] = 0
                entry["started_at"] = 0.0
            continue

        # A crashed service (pidfile present, process gone) was running and died —
        # recover it whether or not it is in the launcher's saved selection. The
        # pidfile is the "was meant to be running" signal; also requiring the
        # selection meant an ad-hoc `start.sh --service X` (which does not update
        # the saved selection) was left dead forever. A stopped service (no
        # pidfile) is only (re)started on an explicit boot sweep, and only when
        # the launcher actually wants it.
        if status["status"] in ("crashed", "degraded"):
            wanted = True
        elif start_stopped and status["status"] == "stopped" and name in selected:
            wanted = True
        else:
            wanted = False
        if not wanted:
            if verbose:
                log("{} is {} — not a crash, leaving alone".format(name, status["status"]))
            continue

        if now < entry["next_attempt"]:
            if verbose:
                log("{} backing off {:.0f}s more".format(name, entry["next_attempt"] - now))
            continue

        orphans = orphan_pids(name)
        if orphans:
            log("{} reports {} but pid(s) {} are still running it — "
                "adopting, not starting a duplicate".format(
                    name, status["status"], ", ".join(str(p) for p in orphans)))
            if not dry_run:
                (ac.PID_DIR / f"{name}.pid").write_text(f"{orphans[0]}\n")
            continue

        if dry_run:
            log("{} is {} — would restart".format(name, status["status"]))
            continue

        log("{} is {} — restarting".format(name, status["status"]))
        result = ac._run_script(ac.START_SCRIPT, ["--service", name])
        # start.sh reporting success is not proof the process stayed up; it
        # skips services whose prerequisites are unset and still exits 0.
        if result["ok"] and _wait_running(name):
            entry["failures"] = 0
            entry["next_attempt"] = 0.0
            entry["started_at"] = time.time()
            log("{} restarted".format(name))
        else:
            entry["failures"] += 1
            delay = _backoff(entry["failures"])
            entry["next_attempt"] = time.time() + delay
            entry["started_at"] = 0.0
            detail = (result.get("output") or "").strip().splitlines()
            reason = detail[-1] if detail else "no output"
            log("{} restart failed (attempt {}, next try in {:.0f}s): {}".format(
                name, entry["failures"], delay, reason))


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Restart crashed EFDI bridges, protocols and layers")
    parser.add_argument("--interval", type=float, default=15.0,
                        help="seconds between sweeps (default: 15)")
    parser.add_argument("--once", action="store_true",
                        help="run a single sweep and exit (for cron/systemd timers)")
    parser.add_argument("--start-stopped", action="store_true",
                        help="also start selected services that have no pidfile — a "
                             "boot-time sweep, NOT safe to leave on alongside stop.sh")
    parser.add_argument("--dry-run", action="store_true",
                        help="report what would be restarted, change nothing")
    parser.add_argument("--check", action="store_true",
                        help="name the services that should run and do not, start nothing")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()
    if args.check:
        down = missing()
        for line in down:
            print(line)
        return 1 if down else 0

    watched = supervisable()
    log("supervising {} services every {:.0f}s (crash-only={})".format(
        len(watched), args.interval, not args.start_stopped))
    if args.verbose:
        log("watching: {}".format(", ".join(watched)))

    state: dict = {}
    while True:
        try:
            if not args.dry_run:
                log_size.trim(ac.PID_DIR.parent / "logs")
            sweep(state, args.start_stopped, args.dry_run, args.verbose)
        except Exception as exc:  # a bad sweep must not kill the supervisor
            log("sweep error: {!r}".format(exc))
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        pass
