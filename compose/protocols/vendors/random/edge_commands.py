"""The signed commands a gateway sends to an edge router: their names, arguments and limits. Data and pure checks only, the same file in both.

This is the SHAPE of a command. What a router accepts is decided by the router: its own list of services and settings, the signature, the
counter, the age and the target are checked there, and nothing here widens them.
"""

from __future__ import annotations

import re

ACTIONS = frozenset({"status", "restart", "restart_pod", "config", "exec", "reboot", "logs", "update", "os_update", "self_destruct"})
SINGLE_ROUTER_ONLY = frozenset({"self_destruct"})      # never as a fleet job: one router, named, with its own typed confirmation
READ_ONLY = frozenset({"status", "logs"})              # change nothing on the router
RETRY_SAFE = frozenset({"status", "logs", "config"})   # a missing answer to these proves nothing was lost

CONFIG_MAX_KEYS, CONFIG_MAX_VALUE = 10, 200
LOG_MAX_LINES, LOG_DEFAULT_LINES = 500, 100
SHELL_MAX = 4000
TIMEOUT_MIN_S, TIMEOUT_MAX_S, TIMEOUT_DEFAULT_S = 1, 900, 60

# Always used with fullmatch: "$" would let a trailing newline through.
KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
SERVICE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")      # the form only: which services exist is the router's list
TAG_RE = re.compile(r"^[A-Za-z0-9._/-]{1,64}$")
WIPE_RE = re.compile(r"^WIPE [A-Za-z0-9._-]{1,255}$")       # a hostname: up to 255 characters

# The name of a T2: `<unit>-inter`, for example u1-inter, or inter<N>. EFDI-Inter, EFDI-RouterIN, EFDI-RouterOUT and EFDI-Site have the same pattern.
T2_NAME = r"(?:inter[1-9][0-9]{0,2}|[a-z0-9]+(?:-[a-z0-9]+)*-inter)"


def _whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _setting(key, value) -> bool:
    return (isinstance(key, str) and bool(KEY_RE.fullmatch(key)) and (isinstance(value, str) or _whole(value))
            and len(str(value)) <= CONFIG_MAX_VALUE and not any(c in str(value) for c in "\n\r\0"))


def _service(args: dict) -> bool:
    return isinstance(args.get("service"), str) and bool(SERVICE_RE.fullmatch(args["service"]))


def validate(action: str, args: dict) -> dict:
    """`args` when they can be right for the action, else ValueError with the reason."""
    if not isinstance(action, str) or action not in ACTIONS:
        raise ValueError(f"action must be one of {sorted(ACTIONS)}")
    if not isinstance(args, dict):
        raise ValueError("args must be an object")
    if action == "config":
        settings = args.get("set")
        if not isinstance(settings, dict) or not 0 < len(settings) <= CONFIG_MAX_KEYS or not all(_setting(k, v) for k, v in settings.items()):
            raise ValueError(f"config needs args {{\"set\": {{KEY: value, ...}}}} with up to {CONFIG_MAX_KEYS} upper-case keys and one-line values; the edge refuses any key it does not allow")
    elif action == "restart":
        if not _service(args):
            raise ValueError("restart needs args {\"service\": name}")
    elif action == "logs":
        if not _service(args):
            raise ValueError(f"logs needs args {{\"service\": name, \"lines\": 1-{LOG_MAX_LINES}}}")
        lines = args.get("lines", LOG_DEFAULT_LINES)
        if not _whole(lines) or not 1 <= lines <= LOG_MAX_LINES:
            raise ValueError(f"lines must be a whole number from 1 to {LOG_MAX_LINES}")
    elif action == "update":
        if bool(args.get("rollback")) == ("to" in args):
            raise ValueError("update needs either {\"to\": tag} or {\"rollback\": true}")
        if "to" in args and (not isinstance(args["to"], str) or not TAG_RE.fullmatch(args["to"]) or args["to"].startswith("-")):
            raise ValueError("to must be a release tag")
    elif action == "os_update":
        if args:
            raise ValueError("os_update takes no arguments")
    elif action == "self_destruct":
        if set(args) != {"confirm"} or not isinstance(args["confirm"], str) or not WIPE_RE.fullmatch(args["confirm"]):
            raise ValueError("self_destruct needs args {\"confirm\": \"WIPE <hostname of that router>\"} and nothing else")
    elif action == "exec":
        argv, shell = args.get("argv"), args.get("shell")
        if (argv is None) == (shell is None):
            raise ValueError("exec needs either argv (a list of strings) or shell (a string)")
        if argv is not None and not (isinstance(argv, list) and argv and all(isinstance(a, str) and a and "\0" not in a for a in argv)):
            raise ValueError("argv must be a non-empty list of strings")
        if shell is not None and (not isinstance(shell, str) or not shell.strip() or "\0" in shell or len(shell) > SHELL_MAX):
            raise ValueError(f"shell must be a non-empty string of at most {SHELL_MAX} characters")
        timeout = args.get("timeout_s", TIMEOUT_DEFAULT_S)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not TIMEOUT_MIN_S <= timeout <= TIMEOUT_MAX_S:
            raise ValueError(f"timeout_s must be a number from {TIMEOUT_MIN_S} to {TIMEOUT_MAX_S}")
    return args
