#!/usr/bin/env python3
"""translator/main.py [route ...]: run the named routes on one session (every route found under protocols/ when none is named)."""
import sys

from translator.engine import run

if __name__ == "__main__":
    run(sys.argv[1:])
