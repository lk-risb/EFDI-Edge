"""dns_retry: a temporary lookup failure is retried, then answered from the last good answer; a missing name fails at once."""

import pathlib
import socket
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "compose"))
import dns_retry  # noqa: E402

AGAIN = socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")


def _wrapped(results, clock=lambda: 1000.0):
    calls, slept = [], []

    def real(host, port, *args, **kwargs):
        calls.append(host)
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    saved = socket.getaddrinfo
    try:
        return dns_retry.install(real, sleep=slept.append, clock=clock), calls, slept
    finally:
        socket.getaddrinfo = saved


def test_a_temporary_failure_is_retried_until_it_resolves():
    dns_retry._good.clear()
    lookup, calls, slept = _wrapped([AGAIN, AGAIN, ["ok"]])
    assert lookup("lt72.lt", 443) == ["ok"] and len(calls) == 3 and slept == [1.0, 2.0]


def test_when_the_retries_run_out_the_last_good_answer_is_used_if_it_is_fresh():
    dns_retry._good.clear()
    now = [1000.0]
    lookup, calls, _ = _wrapped([["first"], AGAIN, AGAIN, AGAIN, AGAIN, AGAIN, AGAIN, AGAIN, AGAIN], clock=lambda: now[0])
    assert lookup("lt72.lt", 443) == ["first"]
    now[0] += 3600
    assert lookup("lt72.lt", 443) == ["first"]
    now[0] += 24 * 3600
    with pytest.raises(socket.gaierror):
        lookup("lt72.lt", 443)


def test_a_name_that_does_not_exist_fails_at_once_and_a_never_resolved_name_fails_after_the_retries():
    dns_retry._good.clear()
    lookup, calls, slept = _wrapped([socket.gaierror(socket.EAI_NONAME, "unknown")])
    with pytest.raises(socket.gaierror):
        lookup("nope.invalid", 80)
    assert len(calls) == 1 and slept == []
    lookup, calls, _ = _wrapped([AGAIN] * 4)
    with pytest.raises(socket.gaierror):
        lookup("never.example", 80)
    assert len(calls) == 4
