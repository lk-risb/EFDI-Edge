"""Makes a name lookup survive the short DNS outages seen on the EFDI gateway (the same code runs there; copied here so every EFDI machine behaves alike).

NetBird's resolver there loses its upstream for several seconds about every ten minutes, and every lookup in that time fails with
"Temporary failure in name resolution" (EAI_AGAIN). install() wraps socket.getaddrinfo so that such a failure is retried a few times, and if
the name still does not resolve, the last good answer for it (not older than a day) is used. Only EAI_AGAIN is handled: a name that does not
exist (EAI_NONAME) fails at once, and TLS still checks the certificate against the name, so a stale address cannot impersonate a host.
sitecustomize.py calls install() for every service; EFDI_DNS_RETRY=0 turns it off.
"""
import socket
import time

RETRY_DELAYS_S = (1.0, 2.0, 4.0)
MAX_STALE_S = 24 * 3600.0
_good: dict = {}


def install(real=None, sleep=time.sleep, clock=time.time):
    real = real or socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        key = (host, port, args, tuple(sorted(kwargs.items())))
        delays = iter(RETRY_DELAYS_S)
        while True:
            try:
                answer = real(host, port, *args, **kwargs)
            except socket.gaierror as exc:
                if exc.errno != socket.EAI_AGAIN:
                    raise
                delay = next(delays, None)
                if delay is not None:
                    sleep(delay)
                    continue
                kept = _good.get(key)
                if kept and clock() - kept[0] <= MAX_STALE_S:
                    return kept[1]
                raise
            _good[key] = (clock(), answer)
            return answer

    socket.getaddrinfo = getaddrinfo
    return getaddrinfo
