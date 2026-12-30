#!/usr/bin/env python3
"""router_watchdog.py — restart the local Zenoh router when it stops accepting clients.

A router can keep listening (and pass a port check) while it refuses every new Zenoh session, and
every service then loops on "Unable to connect to any of [tcp/127.0.0.1:7448]" until someone restarts
it. This opens a real Zenoh session every ROUTER_WATCHDOG_INTERVAL_S, the same way a service does.
After ROUTER_WATCHDOG_FAILS failures in a row it restarts the router, at most once per
ROUTER_WATCHDOG_COOLDOWN_S, and logs it. On by default (ROUTER_WATCHDOG=0 in compose/.env turns it
off): a restart drops every connection for a few seconds and the services reconnect on their own.

The restart depends on how the router runs here:
  native zenohd (EFDI_ZENOH_MODE=native, the Teltonika pod)  stop.sh zenoh, then start.sh --restore
  Docker router                                              docker restart <ROUTER_WATCHDOG_CONTAINER>
A Docker container reported "unhealthy" also counts as a failed probe.

Env:
  ROUTER_WATCHDOG_CONTAINER   Docker container to restart (default efdi-edge-zenoh-router)
  ROUTER_WATCHDOG_INTERVAL_S  seconds between probes (default 30)
  ROUTER_WATCHDOG_FAILS       consecutive failures before a restart (default 4)
  ROUTER_WATCHDOG_COOLDOWN_S  minimum seconds between restarts (default 600)
"""

import os
import subprocess
import time

CONTAINER = os.environ.get("ROUTER_WATCHDOG_CONTAINER", "efdi-edge-zenoh-router")
INTERVAL_S = max(5, int(os.environ.get("ROUTER_WATCHDOG_INTERVAL_S", "30")))
FAILS = max(1, int(os.environ.get("ROUTER_WATCHDOG_FAILS", "4")))
COOLDOWN_S = int(os.environ.get("ROUTER_WATCHDOG_COOLDOWN_S", "600"))
NATIVE = os.environ.get("EFDI_ZENOH_MODE", "") == "native"
SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts")


class Watchdog:
    """step(ok, now) -> True when the router should be restarted now."""

    def __init__(self, fails: int = FAILS, cooldown_s: float = COOLDOWN_S):
        self.fails, self.cooldown_s = fails, cooldown_s
        self.failures = 0
        self.last_restart = float("-inf")

    def step(self, ok: bool, now: float) -> bool:
        if ok:
            self.failures = 0
            return False
        self.failures += 1
        if self.failures >= self.fails and now - self.last_restart >= self.cooldown_s:
            self.failures = 0
            self.last_restart = now
            return True
        return False


def container_unhealthy() -> bool:
    done = subprocess.run(["docker", "inspect", "-f", "{{.State.Health.Status}}", CONTAINER],
                          capture_output=True, text=True, timeout=20)
    return done.returncode == 0 and done.stdout.strip() == "unhealthy"


def probe() -> bool:
    from protocols.vendors.random.gateway import open_session
    if not NATIVE:
        try:
            if container_unhealthy():
                print("router_watchdog: {} is reported unhealthy".format(CONTAINER), flush=True)
                return False
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        open_session().close()
        return True
    except Exception as exc:
        print("router_watchdog: probe failed: {}".format(str(exc)[:120]), flush=True)
        return False


def restart_router() -> None:
    if not NATIVE:
        done = subprocess.run(["docker", "restart", CONTAINER], capture_output=True, text=True, timeout=120)
        print("router_watchdog: docker restart exit {} {}".format(done.returncode, done.stderr.strip()[:200]), flush=True)
        return
    # start.sh --restore starts the router again with the saved selection and skips what already runs.
    stop = subprocess.run([os.path.join(SCRIPTS, "stop.sh"), "zenoh"], capture_output=True, text=True, timeout=60)
    start = subprocess.run([os.path.join(SCRIPTS, "start.sh"), "--restore"], capture_output=True, text=True, timeout=180,
                           env=dict(os.environ, EFDI_NONINTERACTIVE="1"))
    print("router_watchdog: native restart stop={} start={}".format(stop.returncode, start.returncode), flush=True)


def main() -> None:
    dog = Watchdog()
    print("router_watchdog: probing every {}s, restarting the {} router after {} failures in a row".format(
        INTERVAL_S, "native" if NATIVE else CONTAINER, FAILS), flush=True)
    while True:
        if dog.step(probe(), time.time()):
            print("router_watchdog: restarting the router", flush=True)
            restart_router()
        time.sleep(INTERVAL_S)


if __name__ == "__main__":
    main()
