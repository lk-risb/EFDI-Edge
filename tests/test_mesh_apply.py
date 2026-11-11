"""Fleet intent carries the edge mesh: the router leaves itself out, changes its config once, rolls back if the router does not return, and never
lets the mesh hold up settings or a release."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "compose" / "control"))
import edge_control as ec  # noqa: E402
import intent_pull as ip  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
TEMPLATE = (ROOT / "examples" / "zenoh-router.json5.tmpl").read_text().replace("${ZENOH_CONNECT_ENDPOINTS}", '["tls/gw:7447"]')
MESH = {"peers": [{"name": "A-EDGE", "endpoint": "tls/100.64.0.1:7447"}, {"name": "B-EDGE", "endpoint": "tls/100.64.0.2:7447"}, {"name": "C-EDGE", "endpoint": ""}],
        "keys": ["x/A-EDGE/**", "x/B-EDGE/**", "x/C-EDGE/**"], "upstream": ["gateway1"]}


def setup(tmp_path, monkeypatch, me="A-EDGE"):
    monkeypatch.setenv("PARTNER_NAMESPACE", me)
    config, state = tmp_path / "config.json5", tmp_path / "mesh.json"
    config.write_text(TEMPLATE)
    return config, state


def test_the_router_leaves_itself_out_and_keeps_the_mesh_for_update_sh(tmp_path, monkeypatch):
    config, state = setup(tmp_path, monkeypatch)
    restarts = []
    result = ec.apply_mesh(MESH, str(config), str(state), restart=lambda: restarts.append(1), listening=lambda: True)
    text = config.read_text()
    assert result == {"ok": True, "changed": True, "peers": 2} and restarts == [1]
    assert "100.64.0.2:7447" in text and "100.64.0.1" not in text                       # B is dialled, A (this router) is not
    assert 'cert_common_names: ["B-EDGE", "C-EDGE"]' in text and 'cert_common_names: ["gateway1"]' in text
    assert "B-EDGE=tls/100.64.0.2:7447,C-EDGE" in state.read_text()


def test_the_same_mesh_again_changes_and_restarts_nothing(tmp_path, monkeypatch):
    config, state = setup(tmp_path, monkeypatch)
    ec.apply_mesh(MESH, str(config), str(state), restart=lambda: None, listening=lambda: True)
    restarts = []
    assert ec.apply_mesh(MESH, str(config), str(state), restart=lambda: restarts.append(1), listening=lambda: True) == {"ok": True, "changed": False}
    assert restarts == []


def test_a_router_that_does_not_come_back_gets_its_old_config_back(tmp_path, monkeypatch):
    config, state = setup(tmp_path, monkeypatch)
    restarts = []
    result = ec.apply_mesh(MESH, str(config), str(state), restart=lambda: restarts.append(1), listening=lambda: False)
    assert not result["ok"] and config.read_text() == TEMPLATE and len(restarts) == 2


def test_no_mesh_takes_it_out_again(tmp_path, monkeypatch):
    config, state = setup(tmp_path, monkeypatch)
    ec.apply_mesh(MESH, str(config), str(state), restart=lambda: None, listening=lambda: True)
    assert ec.apply_mesh(None, str(config), str(state), restart=lambda: None, listening=lambda: True)["changed"]
    assert config.read_text() == TEMPLATE and not state.exists()


def test_a_bad_mesh_is_refused_and_changes_nothing(tmp_path, monkeypatch):
    config, state = setup(tmp_path, monkeypatch)
    bad = {**MESH, "keys": ["**"]}
    assert not ec.apply_mesh(bad, str(config), str(state), restart=lambda: None, listening=lambda: True)["ok"]
    assert config.read_text() == TEMPLATE


def test_intent_applies_the_mesh_once_per_change_and_a_failure_does_not_block_the_release():
    calls = []
    table = {"apply_settings": lambda s: {"ok": True, "restart": []}, "restart": lambda s: None, "update": lambda a: calls.append(("update", a)),
             "version": lambda: "v1", "update_busy": lambda: False, "last_update": lambda: {}, "apply_mesh": lambda m: calls.append(("mesh", m)) or {"ok": True}}
    payload = {"version": 1, "release": "v2", "settings": {}, "counter": 5, "mesh": MESH}
    state = ip.apply_payload(payload, {}, table, 100.0)
    assert ("mesh", MESH) in calls and state["mesh"]
    calls.clear()
    again = ip.apply_payload({**payload, "counter": 6}, state, table, 200.0)
    assert not any(c[0] == "mesh" for c in calls) and again["mesh"] == state["mesh"]
    calls.clear()
    gone = ip.apply_payload({k: v for k, v in payload.items() if k != "mesh"} | {"counter": 7}, again, table, 300.0)
    assert ("mesh", None) in calls and gone["mesh"] == ""
    table["apply_mesh"] = lambda m: {"ok": False, "error": "boom"}
    failed = ip.apply_payload({**payload, "counter": 8}, {}, table, 400.0)
    assert failed["error"].startswith("mesh:") and failed.get("update_requested") == "v2" and "mesh" not in failed


KEY_LINE = 'me@x namespaces="git" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl'


def test_signers_from_the_intent_are_written_once_and_a_bad_list_changes_nothing(tmp_path):
    target = tmp_path / "allowed_signers"
    assert ec.apply_signers(KEY_LINE + "\n", str(target)) == {"ok": True, "keys": 1} and target.read_text() == KEY_LINE + "\n"
    assert not ec.apply_signers("rm -rf /\n", str(target))["ok"] and target.read_text() == KEY_LINE + "\n"
    calls = []
    table = {"apply_settings": lambda s: {"ok": True, "restart": []}, "restart": lambda s: None, "update": lambda a: None, "version": lambda: "v1",
             "update_busy": lambda: False, "last_update": lambda: {}, "apply_signers": lambda t: calls.append(t) or {"ok": True}}
    payload = {"version": 1, "release": None, "settings": {}, "counter": 5, "signers": KEY_LINE + "\n"}
    state = ip.apply_payload(payload, {}, table, 1.0)
    ip.apply_payload({**payload, "counter": 6}, state, table, 2.0)
    assert calls == [KEY_LINE + "\n"]                                   # the same list is not rewritten every round
