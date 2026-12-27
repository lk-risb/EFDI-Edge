"""Keeps the logs of our programs small, on every system: no logrotate, no systemd. supervisor.py and scripts/edge.py call it."""
import os
import shutil
from pathlib import Path

MOST = 100_000_000      # bytes of one log; on a gateway logrotate cuts at 50 MB before this does (scripts/install-logrotate.sh)


def trim(folder: Path) -> None:
    """Cuts a log that is too big and keeps what it held as <name>.log.old. The programs write at the end of the file, so they go on at its new start."""
    if not folder.is_dir():
        return
    limit = min(MOST, shutil.disk_usage(folder)[0] // 50)
    for log in folder.glob("*.log"):
        if log.stat().st_size > limit:
            old = Path(f"{log}.old")
            try:
                shutil.copyfile(log, old)
            except OSError:      # the disk is full: room counts more than the old lines
                old.unlink(missing_ok=True)
            os.truncate(log, 0)
