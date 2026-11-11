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


def test_every_gateway_is_dialled_and_the_one_already_dialled_is_not_listed_twice(tmp_path, monkeypatch):
    config, state = setup(tmp_path, monkeypatch)
    mesh = {**MESH, "gateways": ["tls/gw:7447", "tls/gw-b:7447"], "upstream": ["gw-a", "gw-b"]}
    assert ec.apply_mesh(mesh, str(config), str(state), restart=lambda: None, listening=lambda: True)["ok"]
    text = config.read_text()
    import re
    connect = re.search(r"connect:.*?\]", text, re.S).group(0)
    assert connect.count('"tls/gw:7447"') == 1 and '"tls/gw-b:7447"' in connect and 'cert_common_names: ["gw-a", "gw-b"]' in text
    assert "tls/gw-b:7447" in state.read_text()                     # update.sh keeps it
    lone = {"peers": [{"name": "A-EDGE", "endpoint": ""}], "keys": ["x/A-EDGE/**"], "upstream": ["gw-a", "gw-b"], "gateways": ["tls/gw-b:7447"]}
    config.write_text(TEMPLATE)
    assert ec.apply_mesh(lone, str(config), str(state), restart=lambda: None, listening=lambda: True)["ok"] and '"tls/gw-b:7447"' in config.read_text()


def test_a_router_obeys_every_gateway_it_was_told_about_and_forgets_a_removed_one(tmp_path, monkeypatch):
    path = str(tmp_path / "gateways.json")
    before = set(ec.SIGNERS)
    same_object = ec.SIGNERS
    try:
        assert ec.apply_gateways([{"name": "gw-a", "url": "https://gw-a.example/"}, {"name": "gw-b", "url": "https://10.0.0.2:1414"}], path) == {"ok": True, "gateways": 2}
        assert {"gw-a", "gw-b"} <= ec.SIGNERS and ec.SIGNERS is same_object and set(ec.BASE_SIGNERS) <= ec.SIGNERS
        assert [g["url"] for g in ec.known_gateways(path)] == ["https://gw-a.example", "https://10.0.0.2:1414"]
        assert ec.apply_gateways([{"name": "gw-a", "url": "https://gw-a.example"}], path)["ok"] and "gw-b" not in ec.SIGNERS
        for bad in ([{"name": "gw a", "url": "https://x"}], [{"name": "gw", "url": "http://x"}], "x", [{"name": "g", "url": "https://x"}] * 17):
            assert not ec.apply_gateways(bad, path)["ok"]
        assert "gw-a" in ec.SIGNERS                                  # a refused list changes nothing
    finally:
        ec.SIGNERS.clear()
        ec.SIGNERS.update(before)


def test_intent_hands_the_gateway_list_over_once():
    calls = []
    table = {"apply_settings": lambda s: {"ok": True, "restart": []}, "restart": lambda s: None, "update": lambda a: None, "version": lambda: "v1",
             "update_busy": lambda: False, "last_update": lambda: {}, "apply_gateways": lambda g: calls.append(g) or {"ok": True}}
    gateways = [{"name": "gw-a", "url": "https://gw-a.example"}]
    payload = {"version": 1, "release": None, "settings": {}, "counter": 5, "gateways": gateways}
    state = ip.apply_payload(payload, {}, table, 1.0)
    ip.apply_payload({**payload, "counter": 6}, state, table, 2.0)
    assert calls == [gateways]
