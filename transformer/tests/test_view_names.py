"""The names of the views of a track are written once, in track_views.py; every reader asks view_of()."""
import pathlib
import re

from protocols.vendors.random import track_views

BASE = "xx/org/gateway1/air/sapient/unknown/aircraft/a1"


def test_view_of_a_key():
    assert track_views.view_of(BASE + "/tracks/v1") == "json" == track_views.view_of("xx/weather/stations")
    for view in ("sapient", "proto", "raw", "asterix"):
        assert track_views.view_of(track_views.view_key(BASE, view)) == view
    assert track_views.view_of(BASE + "/json/tracks/v1") == "json"


def test_nobody_else_writes_the_list():
    root = pathlib.Path(__file__).resolve().parents[2]
    lists = re.compile(r"""["']sapient["'],\s*["']proto["'],\s*["']raw["']""")
    found = [str(p.relative_to(root)) for top in ("transformer", "compose", "c2") for p in (root / top).rglob("*.py")
             if not {"tests", "generated", "node_modules", "state", ".venv"} & set(p.relative_to(root).parts) and lists.search(p.read_text(encoding="utf-8", errors="ignore"))]
    assert [f for f in found if not f.endswith("track_views.py")] == []
