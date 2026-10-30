#!/usr/bin/env python3
"""Fail when compose/requirements.lock no longer matches the requirements files it was compiled from (offline; no network needed).

The sources are read from the lock's own header ("uv pip compile ... <files> -o ..."). Every `name==version` pin in a source must appear in the
lock with the same version; otherwise someone edited a requirements file and forgot `tools/relock.sh`, and installs would silently keep the old version.
Exit 0 when current (or when there is no lock), 1 when stale.
"""

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
PIN = re.compile(r"^([A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?\s*==\s*([^\s#;\\]+)")


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def pins(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        m = PIN.match(line.strip())
        if m:
            out[norm(m.group(1))] = m.group(2)
    return out


def stale(root: pathlib.Path = ROOT) -> list[str]:
    lock = root / "compose" / "requirements.lock"
    if not lock.is_file():
        return []
    text = lock.read_text()
    header = next((ln for ln in text.splitlines() if "uv pip compile" in ln), "")
    sources = [t for t in header.split() if t.endswith(".txt")]
    if not sources:
        return ["requirements.lock has no 'uv pip compile' header naming its sources; run tools/relock.sh"]
    locked = pins(text)
    problems = []
    for src in sources:
        path = root / src
        if not path.is_file():
            problems.append("{}: named in the lock header but missing".format(src))
            continue
        for name, version in pins(path.read_text()).items():
            if locked.get(name) != version:
                problems.append("{}: {}=={} but the lock has {}; run tools/relock.sh".format(src, name, version, locked.get(name, "nothing")))
    return problems


if __name__ == "__main__":
    found = stale()
    print("\n".join(found) if found else "requirements.lock is current")
    sys.exit(1 if found else 0)
