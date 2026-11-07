"""Which fields a translator leaves out (doctrine: loss is allowed for extra detail, never silent).

A translator (the SAPIENT and protobuf views of a track) calls `note(translator, dropped_keys)` with the keys of the source track it did not
carry over. The first time a field is dropped by a translator it is logged once; `snapshot()` returns the running counts for status/metrics.
The JSON view of a track carries everything, so nothing dropped here is lost from the fabric.
"""

from __future__ import annotations

import threading
import time

_LOCK = threading.Lock()
_COUNTS: dict[str, dict[str, int]] = {}
_SUMMARY_EVERY_S = 600.0
_last_summary = time.monotonic()
_MAX_FIELDS = 500             # a runaway key set (ids used as keys) must not grow the table without end


def note(translator: str, dropped) -> None:
    global _last_summary
    keys = [k for k in dropped if isinstance(k, str) and not k.startswith("_")]
    if not keys:
        return
    now = time.monotonic()
    new = []
    with _LOCK:
        table = _COUNTS.setdefault(translator, {})
        for key in keys:
            if key in table:
                table[key] += 1
            elif len(table) < _MAX_FIELDS:
                table[key] = 1
                new.append(key)
        summary = now - _last_summary >= _SUMMARY_EVERY_S
        if summary:
            _last_summary = now
            top = sorted(((t, k, n) for t, fields in _COUNTS.items() for k, n in fields.items()), key=lambda row: -row[2])[:10]
    if new:
        print(f"[translate] {translator} does not carry: {', '.join(sorted(new)[:20])}{' …' if len(new) > 20 else ''} (the JSON view keeps them)", flush=True)
    if summary:
        print("[translate] most dropped so far: " + "; ".join(f"{t}.{k}={n}" for t, k, n in top), flush=True)


def snapshot() -> dict[str, dict[str, int]]:
    with _LOCK:
        return {translator: dict(fields) for translator, fields in _COUNTS.items()}


def reset() -> None:
    with _LOCK:
        _COUNTS.clear()
