"""The engine's import name. The engine, its tests and the tools say `from translator import engine`, as in the repositories this code is
shared with, so those files stay byte-identical to their source. This module makes that name resolve to this folder: with `transformer/`
on the path, `translator.engine` is `transformer/engine.py`. Nothing else belongs here."""
import os

__path__ = [os.path.dirname(os.path.abspath(__file__))]
