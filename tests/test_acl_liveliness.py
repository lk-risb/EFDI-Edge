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
