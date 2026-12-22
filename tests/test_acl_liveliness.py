"""Presence tokens are liveliness messages, a separate ACL message type: a default-deny router drops them unless the rules name them."""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
LIVELINESS = {"liveliness_token", "declare_liveliness_subscriber", "liveliness_query"}


def rule_messages(rule_id: str) -> set[str]:
    text = (ROOT / "examples" / "zenoh-router.json5.tmpl").read_text()
    match = re.search(r'id: "%s",[^\n]*\n\s*messages: \[([^\]]*)\]' % re.escape(rule_id), text)
    assert match, rule_id
    return set(re.findall(r'"([a-z_]+)"', match.group(1)))


def test_rules_that_carry_data_also_carry_presence():
    for rule_id in ("pod-firstparty", "pod-inbound"):
        assert LIVELINESS <= rule_messages(rule_id), rule_id


def test_first_party_rule_also_matches_the_advanced_publisher_chunks():
    """`<root>/**` does not match the verbatim '@adv' chunks (cache queryable, heartbeat, token): without them a cut link is never recovered."""
    text = (ROOT / "examples" / "zenoh-router.json5.tmpl").read_text()
    match = re.search(r'id: "pod-firstparty".*?key_exprs: \[([^\]]*)\]', text, re.S)
    assert match and "${DATA_TOPIC_ROOT}/**/@adv/**" in match.group(1)


def test_the_router_neither_searches_for_routers_nor_tells_a_neighbour_the_addresses_of_the_others():
    text = (ROOT / "examples" / "zenoh-router.json5.tmpl").read_text()
    assert "scouting: { multicast: { enabled: false }, gossip: { enabled: false } }," in text


def test_an_edge_carries_no_map_and_no_config_of_other_routers():
    """No program on an edge reads or writes these keys: every certificate of the authority could use them."""
    text = (ROOT / "examples" / "zenoh-router.json5.tmpl").read_text()
    assert "@topology" not in text and "@config" not in text and "pod-federation-config" not in text
