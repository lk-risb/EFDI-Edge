#!/usr/bin/env python3
"""git credential helper for unattended updates: asks the gateway for the Forgejo read credential and keeps it nowhere.

update.sh has no terminal when the gateway starts it (edge-control). git then runs this helper (`credential.helper=!python3 fetch_deploy_credentials.py`,
called as `... get` with the wanted host on stdin). The helper signs a short request with this router's own certificate and key
(the same signing the gateway uses for its commands, signed_command.py) and posts it over TLS, checked against the EFDI CA root, to
$GATEWAY_WEBUI_URL/api/deploy-credentials/fetch. The gateway answers only a router (a certificate name ending in -edge or -inter), once per request.
The answer goes straight to git on stdout; nothing is written to disk, put in a URL or printed anywhere else. It answers only for the host the
gateway names, so a redirect to another host gets nothing. On any problem it says why (never the secret) on stderr and gives git nothing.

Env: GATEWAY_WEBUI_URL, PARTNER_NAMESPACE, EFDI_CERT_DIR (certificate <ns>-cert.pem, key <ns>-key.pem, root efdi-ca-root.pem).
"""

import json
import os
import ssl
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from signed_command import sign  # noqa: E402

TIMEOUT_S = 15


def build_request(key_pem: bytes, chain_pem: bytes, now: float | None = None) -> bytes:
    now = time.time() if now is None else now
    payload = {"action": "fetch", "target": "deploy-credentials", "issued_at": now, "counter": int(now * 1000)}
    return json.dumps(sign(payload, key_pem, chain_pem)).encode()


def fetch(base_url: str, root_path: str, body: bytes, urlopen=None) -> dict:
    if not base_url.startswith("https://"):
        raise ValueError("GATEWAY_WEBUI_URL must be an https:// address")
    request = urllib.request.Request(base_url.rstrip("/") + "/api/deploy-credentials/fetch", data=body, headers={"Content-Type": "application/json"}, method="POST")
    if urlopen is None:
        context = ssl.create_default_context(cafile=root_path)
        urlopen = lambda req, timeout: urllib.request.urlopen(req, timeout=timeout, context=context)    # noqa: E731
    with urlopen(request, timeout=TIMEOUT_S) as response:
        return json.loads(response.read())


def wanted_host(stdin) -> str:
    host = ""
    for line in stdin:
        line = line.strip()
        if not line:
            break
        key, _, value = line.partition("=")
        if key == "host":
            host = value
    return host


def main(argv: list[str], stdin, stdout, stderr, env=None, urlopen=None) -> int:
    env = os.environ if env is None else env
    if argv[1:2] != ["get"]:
        return 0
    host = wanted_host(stdin)
    namespace, cert_dir, base = env.get("PARTNER_NAMESPACE", ""), env.get("EFDI_CERT_DIR", ""), env.get("GATEWAY_WEBUI_URL", "")
    try:
        with open(os.path.join(cert_dir, namespace + "-key.pem"), "rb") as key, open(os.path.join(cert_dir, namespace + "-cert.pem"), "rb") as cert:
            body = build_request(key.read(), cert.read())
        answer = fetch(base, os.path.join(cert_dir, "efdi-ca-root.pem"), body, urlopen)
    except Exception as exc:  # noqa: BLE001 - say what failed, never what the secret is
        stderr.write("deploy credentials: not available ({})\n".format(type(exc).__name__))
        return 0
    if answer.get("host") != host or not answer.get("username") or not answer.get("password"):
        return 0
    stdout.write("username={}\npassword={}\n".format(answer["username"], answer["password"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv, sys.stdin, sys.stdout, sys.stderr))
