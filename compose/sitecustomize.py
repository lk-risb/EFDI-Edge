"""Puts a local-time timestamp in front of every line a service writes to stdout or stderr, and installs dns_retry.

start.sh exports compose/ on PYTHONPATH, so Python imports this file on every start and the service logs under
${POD_STATE_DIR}/logs/ become one timestamped line per event (for log export and report analysis).
It does nothing on a terminal, so interactive runs, tests and tools look as before; EFDI_LOG_STAMP=0 turns it off.
A line that already starts with a date (supervisor.py's own "[2026-..." lines) is left as it is.
"""
import os
import re
import sys
import threading
import time

_DATED = re.compile(r"\[?\d{4}-\d\d-\d\d[T ]")


class _Stamped:
    def __init__(self, stream):
        self._stream = stream
        self._at_line_start = True
        self._lock = threading.Lock()

    def write(self, text):
        if not isinstance(text, str) or not text:
            return self._stream.write(text)
        with self._lock:
            out = []
            for line in text.splitlines(keepends=True):
                if self._at_line_start and not _DATED.match(line):
                    out.append(time.strftime("%Y-%m-%dT%H:%M:%S%z "))
                out.append(line)
                self._at_line_start = line.endswith("\n")
            return self._stream.write("".join(out))

    def __getattr__(self, name):          # flush, fileno, isatty, encoding, reconfigure ...
        return getattr(self._stream, name)


if os.environ.get("EFDI_LOG_STAMP", "1") != "0":
    for _name in ("stdout", "stderr"):
        _stream = getattr(sys, _name, None)
        if _stream is not None and not _stream.isatty():
            setattr(sys, _name, _Stamped(_stream))

if os.environ.get("EFDI_DNS_RETRY", "1") != "0":
    try:
        import dns_retry
        dns_retry.install()
    except Exception:                      # a lookup helper must never stop a service from starting
        pass
