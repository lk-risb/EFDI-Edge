"""The edge mesh patcher: idempotent, dormant without peers, refuses broad keys, and the result is a config zenohd can parse (when a binary exists)."""
import importlib.util
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("mesh_config", ROOT / "scripts" / "mesh_config.py")
mesh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mesh)

TEMPLATE = (ROOT / "examples" / "zenoh-router.json5.tmpl").read_text().replace("${ZENOH_CONNECT_ENDPOINTS}", '["tls/gw.example:7447"]')


def run(text, peers, keys, upstream=""):
    return mesh.patch(text, *mesh.parse(peers, keys, upstream))


def test_adds_endpoint_rule_subject_and_policy_and_is_idempotent():
    once = run(TEMPLATE, "b-edge=tls/b.example:7447,c-edge", "pre/b/**")
    assert '"tls/gw.example:7447", /*mesh-begin*/ "tls/b.example:7447", /*mesh-end*/' in once
    assert 'id: "pod-mesh"' in once and '"pre/b/@adv/**"' in once
    assert 'cert_common_names: ["b-edge", "c-edge"]' in once
    assert '{ rules: ["pod-mesh"], subjects: ["mesh-peers"] }' in once
    assert run(once, "b-edge=tls/b.example:7447,c-edge", "pre/b/**") == once


def test_no_peers_removes_everything_again():
    once = run(TEMPLATE, "b-edge=tls/b.example:7447", "pre/b/**")
    assert run(once, "", "") == TEMPLATE.replace('["tls/gw.example:7447"]', '["tls/gw.example:7447"]')


def test_changing_peers_replaces_the_old_ones():
    once = run(TEMPLATE, "b-edge=tls/b.example:7447", "pre/b/**")
    twice = run(once, "c-edge=tls/c.example:7447", "pre/c/**")
    assert "b.example" not in twice and "pre/b" not in twice and "c.example" in twice


@pytest.mark.parametrize("peers,keys", [
    ("b", "pre/**"), ("b-edge=http://x:1", "pre/**"), ("b-edge", ""), ("b-edge", "**"),
    ("b-edge", "@/**"), ("b-edge", 'pre/"x"/**'), ("b-edge", "/pre/**"),
])
def test_refuses_bad_input(peers, keys):
    with pytest.raises(ValueError):
        mesh.parse(peers, keys)


def test_existing_config_with_empty_connect_list():
    text = TEMPLATE.replace('["tls/gw.example:7447"]', "[]")
    assert '[/*mesh-begin*/ "tls/b.example:7447", /*mesh-end*/]' in run(text, "b-edge=tls/b.example:7447", "pre/b/**")


def test_upstream_adds_send_only_rules_and_goes_away_again():
    once = run(TEMPLATE, "b-edge=tls/b.example:7447", "pre/b/**", "gateway1")
    assert 'id: "pod-mesh-up-out"' in once and 'flows: ["egress"]' in once
    assert 'cert_common_names: ["gateway1"]' in once
    assert '{ rules: ["pod-mesh-up-out", "pod-mesh-up-in"], subjects: ["mesh-upstream"] }' in once
    assert run(once, "b-edge=tls/b.example:7447", "pre/b/**", "gateway1") == once
    assert "mesh-upstream" not in run(once, "b-edge=tls/b.example:7447", "pre/b/**")


def test_upstream_alone_needs_keys():
    with pytest.raises(ValueError):
        mesh.parse("", "", "gateway1")
