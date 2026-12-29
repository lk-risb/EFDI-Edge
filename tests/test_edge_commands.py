"""edge_commands: the shape of the signed commands a gateway sends to an edge router. The same file in the gateway and in the edge."""

import re

import pytest

from protocols.vendors.random import edge_commands as ec

GOOD = [
    ("status", {}), ("reboot", {}), ("restart_pod", {}), ("os_update", {}),
    ("restart", {"service": "presence"}), ("restart", {"service": "a" * 64}),
    ("logs", {"service": "presence"}), ("logs", {"service": "presence", "lines": 1}), ("logs", {"service": "presence", "lines": 500}),
    ("config", {"set": {"EDGE_TRANSLATE": "1"}}), ("config", {"set": {"K" + str(i): 1 for i in range(10)}}), ("config", {"set": {"K" * 64: "x" * 200}}),
    ("update", {"to": "v1.2.0"}), ("update", {"rollback": True}), ("update", {"to": "v1", "rollback": False}),
    ("exec", {"argv": ["ls", "-l"]}), ("exec", {"shell": "echo $((1+1))\n", "timeout_s": 900}), ("exec", {"argv": ["ls"], "timeout_s": 1.5}), ("exec", {"shell": "x" * 4000}),
    ("self_destruct", {"confirm": "WIPE site-a"}), ("self_destruct", {"confirm": "WIPE " + "a" * 255}),      # a Mac names itself with more than 64
]

BAD = [
    ("bogus", {}), ("", {}), (None, {}), (["status"], {}), ("status\n", {}),
    ("status", None), ("status", []), ("status", "x"),
    *[(a, {"service": s}) for a in ("restart", "logs") for s in (None, 5, "", "a b", "a/b", "x;rm", "$(x)", "presence\n", "a" * 65, "ü")],
    ("restart", {}), ("logs", {}),
    *[("logs", {"service": "presence", "lines": n}) for n in (0, 501, "5", 1.5, True, None)],
    ("config", {}), ("config", {"set": {}}), ("config", {"set": []}), ("config", {"set": {"K" + str(i): 1 for i in range(11)}}),
    *[("config", {"set": {k: "1"}}) for k in ("lower", "K\n", "K" * 65, 5)],
    *[("config", {"set": {"K": v}}) for v in (True, 1.5, None, [], "x" * 201, 10 ** 300, "a\nB=1", "a\rb", "a\0b", "a\n")],
    ("update", {}), ("update", {"rollback": False}), ("update", {"to": "v1", "rollback": True}),
    *[("update", {"to": t}) for t in (None, 5, "", "-x", "a b", "x;rm", "v1\n", "a" * 65)],
    ("os_update", {"to": "v1"}),
    ("self_destruct", {}), ("self_destruct", {"confirm": "WIPE site-a", "also": 1}),
    *[("self_destruct", {"confirm": c}) for c in (None, "WIPE", "wipe site-a", "WIPE site-a\n", "WIPE a;b", "WIPE " + "a" * 256)],
    ("exec", {}), ("exec", {"argv": ["ls"], "shell": "ls"}), ("exec", {"argv": "ls"}), ("exec", {"argv": []}), ("exec", {"argv": [""]}), ("exec", {"argv": [1]}), ("exec", {"argv": ["a\0b"]}),
    ("exec", {"shell": ""}), ("exec", {"shell": "  "}), ("exec", {"shell": 5}), ("exec", {"shell": "a\0b"}), ("exec", {"shell": "x" * 4001}),
    *[("exec", {"argv": ["ls"], "timeout_s": t}) for t in (0, 0.5, 901, "60", True, None, float("nan"), float("inf"))],
]


@pytest.mark.parametrize("action,args", GOOD)
def test_a_well_formed_command_is_returned_unchanged(action, args):
    assert ec.validate(action, args) is args


@pytest.mark.parametrize("action,args", BAD)
def test_a_malformed_command_is_a_value_error(action, args):
    with pytest.raises(ValueError):
        ec.validate(action, args)


def test_the_commands_and_the_rules_about_them():
    assert ec.ACTIONS == {"status", "restart", "restart_pod", "config", "exec", "reboot", "logs", "update", "os_update", "self_destruct"}
    assert ec.SINGLE_ROUTER_ONLY == {"self_destruct"}
    assert ec.RETRY_SAFE == {"status", "logs", "config"}
    assert ec.READ_ONLY == {"status", "logs"}
    assert {a for a, _ in GOOD} == ec.ACTIONS


def test_it_needs_the_standard_library_only():
    import ast
    import sys
    tree = ast.parse(open(ec.__file__, encoding="utf-8").read())
    modules = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names] + [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert {m.split(".")[0] for m in modules} <= sys.stdlib_module_names


# EFDI-Inter, EFDI-RouterIN and EFDI-Site test their own copy of the pattern with the same names.
@pytest.mark.parametrize("name", ["inter1", "inter9", "inter999", "u1-inter", "u2-inter", "u3-inter", "u3-north-1-inter", "1-inter"])
def test_a_t2_name(name):
    assert re.fullmatch(ec.T2_NAME, name)


@pytest.mark.parametrize("name", ["", "inter", "inter0", "inter01", "inter1000", "-inter", "--inter", "a--b-inter", "U1-inter", "u1_inter", "s.p-inter", "u1-inter\n", "inter1\n", "u1-inter/x", "u1-inter*",
                                  "$*-inter", "u1-inter1", "u1-inter-edge", "inter1-edge", "a-edge", "gateway4", "routerin4", "routerin4-none0", "none0", "swarm4-router1", "u1-inter-router1",
                                  "inter1-router1"])
def test_no_other_name_is_a_t2_name(name):
    assert not re.fullmatch(ec.T2_NAME, name)
