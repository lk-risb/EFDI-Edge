"""What supervisor.py asks about the services of this router: their names, whether each one runs, and how to start one. The gateway has a module of the
same name that also serves its console; a router has no console and nothing here listens on a port."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATE_DIR = Path(os.environ.get("POD_STATE_DIR", str(ROOT / "compose" / "state")))
PID_DIR = STATE_DIR / ".pids"
START_SCRIPT = ROOT / "scripts" / "start.sh"

# service of scripts/start.sh -> what its command line holds
SERVICE_SOURCES = {
    "zenoh": "",
    "supervisor": "control/supervisor.py",
    "cert-renewer": "scripts/pki/renew-step-identities.sh",
    "presence": "control/presence.py",
    "router-watchdog": "control/router_watchdog.py",
    "edge-udp-ingress": "bridges/edge_udp_ingress_bridge.py",
    "edge-control": "control/edge_control.py",
    "edge-translate": "transformer/main.py cat",          # one process for each ASTERIX category, each with its own PID file
}
SERVICE_NAMES = list(SERVICE_SOURCES)


def _service_kind(name: str, _source: str) -> str:
    """supervisor.py watches every kind but infrastructure: router-watchdog looks after the router, and nothing can restart itself."""
    return "infrastructure" if name in ("zenoh", "supervisor") else "bridge"


def _alive(pid_file: Path, source: str) -> bool:
    """The process of the PID file runs and is this service: the system gives an old number to a new program."""
    try:
        command = Path(f"/proc/{int(pid_file.read_text())}/cmdline").read_bytes()
    except (OSError, ValueError):
        return False
    return source in command.replace(b"\0", b" ").decode("utf-8", "replace")


def _blocked() -> set[str]:
    """The services that start.sh would not start now: switched off, or not configured."""
    lines = _run_script(START_SCRIPT, ["--check-all"])["output"].splitlines()
    return {line.split("\t")[0] for line in lines if "\tblocked" in line}


def _service_status(name: str) -> dict:
    """`crashed` = started and gone (stop.sh takes the PID file away), `stopped` = not started or stopped on purpose."""
    files = sorted(PID_DIR.glob(f"{name}-cat*.pid" if name == "edge-translate" else f"{name}.pid"))
    running = bool(files) and all(_alive(file, SERVICE_SOURCES[name]) for file in files)
    status = "running" if running else "stopped" if not files else "needs-config" if name in _blocked() else "crashed"
    return {"name": name, "running": running, "status": status}


def _selected() -> list[str]:
    """The services chosen in the launcher menu."""
    try:
        lines = (STATE_DIR / "launcher-state.env").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [name for line in lines if line.startswith("SELECTED_SERVICES=") for name in line.partition("=")[2].split(",") if name in SERVICE_NAMES]


def _run_script(script: Path, args: list[str]) -> dict:
    try:
        done = subprocess.run([str(script), *args], cwd=ROOT, env={**os.environ, "EFDI_NONINTERACTIVE": "1"}, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=45, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "output": str(exc)}
    return {"ok": done.returncode == 0, "output": (done.stdout + done.stderr).strip()}
