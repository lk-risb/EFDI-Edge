"""patch_acl.py: an old router config gets the liveliness types, once, and only in the two data rules."""

import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import patch_acl  # noqa: E402

OLD = '''rules: [
  { id: "pod-firstparty", messages: ["put", "delete", "declare_subscriber", "query", "declare_queryable", "reply"], flows: ["egress"] },
  { id: "pod-inbound", messages: ["declare_subscriber", "query", "put", "reply"], flows: ["egress"] },
  { id: "pod-admin-introspect", messages: ["query", "reply"], flows: ["egress"] },
  { id: "pod-federation-config", messages: ["put", "declare_subscriber"], flows: ["egress"] },
]'''


def test_old_config_is_patched_in_the_two_data_rules_only():
    new, changed = patch_acl.patch(OLD)
    assert changed == 2
    assert new.count("liveliness_token") == 2
    assert new.count("declare_liveliness_subscriber") == 2 and new.count("liveliness_query") == 2
    assert '"pod-admin-introspect", messages: ["query", "reply"]' in new          # untouched
    assert '"pod-federation-config", messages: ["put", "declare_subscriber"]' in new


def test_second_run_changes_nothing():
    once, _ = patch_acl.patch(OLD)
    again, changed = patch_acl.patch(once)
    assert changed == 0 and again == once


def test_the_real_template_is_already_fine():
    text = (ROOT / "examples" / "zenoh-router.json5.tmpl").read_text()
    assert patch_acl.patch(text)[1] == 0


def test_cli_exit_codes(tmp_path):
    cfg = tmp_path / "config.json5"
    cfg.write_text(OLD)
    run = lambda: subprocess.run([sys.executable, str(ROOT / "scripts" / "patch_acl.py"), str(cfg)], capture_output=True, text=True)
    first = run()
    assert first.returncode == 10 and list(tmp_path.glob("config.json5.bak-liveliness-*"))
    assert run().returncode == 0
    assert subprocess.run([sys.executable, str(ROOT / "scripts" / "patch_acl.py"), str(tmp_path / "missing")]).returncode == 2
