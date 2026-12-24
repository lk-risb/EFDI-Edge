"""The router's side of fleet intent: pull a signed intent document from the gateway and apply it with the actuators this router already has.

Every few minutes (jittered, backing off while the gateway cannot be reached) the router posts a request signed with its own certificate to
$GATEWAY_WEBUI_URL/api/intent/fetch and gets back a document signed by the gateway. The document is checked like a command (the gateway's signature and
chain, addressed to this router, fresh, a higher counter than the last one accepted). It carries the settings every router should have, and maybe a release
to move to or a rollback. Settings go through apply_settings (validated, backed up) and the services they name are restarted; a release or rollback starts
update.sh detached, exactly like the `update` command. The applied version and any error are written to intent-applied.json and reported in `status`, which
is how the gateway knows the router converged. Nothing here decides or orders anything: an update that failed for this release is not tried again.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import ssl
import time
import urllib.request

from signed_command import CommandError, sign, verify

BASE_S = 300
MAX_BACKOFF_S = 3600
TIMEOUT_S = 20


def read_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(path: str, state: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle)
    os.replace(tmp, path)


def fetch(base_url: str, root_path: str, key_pem: bytes, chain_pem: bytes, now: float, urlopen=None) -> dict:
    if not base_url.startswith("https://"):
        raise ValueError("GATEWAY_WEBUI_URL must be an https:// address")
    body = json.dumps(sign({"action": "intent", "target": "intent", "issued_at": now, "counter": int(now * 1000)}, key_pem, chain_pem)).encode()
    request = urllib.request.Request(base_url.rstrip("/") + "/api/intent/fetch", data=body, headers={"Content-Type": "application/json"}, method="POST")
    if urlopen is None:
        context = ssl.create_default_context(cafile=root_path)
        urlopen = lambda req, timeout: urllib.request.urlopen(req, timeout=timeout, context=context)    # noqa: E731
    with urlopen(request, timeout=TIMEOUT_S) as response:
        return json.loads(response.read())


def apply_payload(payload: dict, state: dict, hooks: dict, now: float) -> dict:
    """Apply one verified intent and return the new state. `hooks`: apply_settings(dict), restart(service), update(args), version(), update_busy(), last_update()."""
    new = {**state, "counter": payload["counter"], "at": int(now), "error": None}
    if payload.get("hold") is True:
        hooks["hold"]()
        return {**new, "error": "the gateway removed this router: it sends no sensor data"}
    version = payload.get("version", 0)
    if version > state.get("version", 0):
        settings = payload.get("settings") or {}
        if settings:
            result = hooks["apply_settings"](settings)
            if not result.get("ok"):
                new["error"] = str(result.get("error", "settings refused"))[:200]
                return new                                                  # the version stays where it was: it is tried again next round
            for service in result.get("restart", []):
                hooks["restart"](service)
        new["version"] = version
    mesh = payload.get("mesh") if isinstance(payload.get("mesh"), dict) else None
    mesh_digest = hashlib.sha256(json.dumps(mesh, sort_keys=True).encode()).hexdigest()[:16] if mesh else ""
    if "apply_mesh" in hooks and mesh_digest != state.get("mesh", ""):
        result = hooks["apply_mesh"](mesh)                       # None = the gateway no longer declares a mesh: take ours out
        if result.get("ok"):
            new["mesh"] = mesh_digest
        else:
            new["error"] = ("mesh: " + str(result.get("error", "refused")))[:200]      # tried again next round; settings and release are not held up by it
    gateways = payload.get("gateways") if isinstance(payload.get("gateways"), list) else []
    gateways_digest = hashlib.sha256(json.dumps(gateways, sort_keys=True).encode()).hexdigest()[:16] if gateways else ""
    if "apply_gateways" in hooks and gateways_digest != state.get("gateways", ""):
        result = hooks["apply_gateways"](gateways)               # every gateway this router obeys and may ask; [] = back to the one it was installed with
        if result.get("ok"):
            new["gateways"] = gateways_digest
        else:
            new["error"] = ("gateways: " + str(result.get("error", "refused")))[:200]
    signers = payload.get("signers") if isinstance(payload.get("signers"), str) else ""
    if signers and "apply_signers" in hooks and hashlib.sha256(signers.encode()).hexdigest()[:16] != state.get("signers", ""):
        result = hooks["apply_signers"](signers)                 # who may sign a release: the gateway's list becomes this router's allowed_signers
        if result.get("ok"):
            new["signers"] = hashlib.sha256(signers.encode()).hexdigest()[:16]
        else:
            new["error"] = ("signers: " + str(result.get("error", "refused")))[:200]
    release, last = payload.get("release"), hooks["last_update"]() or {}
    if payload.get("rollback"):
        if state.get("rollback_for") != version and not hooks["update_busy"]():
            hooks["update"]({"rollback": True})
            new["rollback_for"] = version
    elif release and release != hooks["version"]() and not hooks["update_busy"]():
        if not (last.get("state") == "done" and last.get("to") == release and last.get("rc") not in (0, None)):      # never retry an update that failed
            hooks["update"]({"to": release})
            new["update_requested"] = release
    return new


def run_once(env: dict, root_pem: bytes, state_path: str, hooks: dict, signers: set[str], now: float | None = None, urlopen=None) -> dict:
    now = time.time() if now is None else now
    name, cert_dir = env["PARTNER_NAMESPACE"], env["EFDI_CERT_DIR"]
    state = read_state(state_path)
    with open(os.path.join(cert_dir, name + "-key.pem"), "rb") as key, open(os.path.join(cert_dir, name + "-cert.pem"), "rb") as cert:
        key_pem, chain_pem = key.read(), cert.read()
    # Any gateway will do: the one this router was installed with first, then the others it has been told about. The first that answers with a
    # valid intent is used; the error of the last one is raised when none does.
    urls = [env["GATEWAY_WEBUI_URL"]] + [u for u in (hooks.get("gateway_urls") or (lambda: []))() if u != env["GATEWAY_WEBUI_URL"]]
    payload, failure = None, None
    for url in [u for u in urls if u]:
        try:
            envelope = fetch(url, os.path.join(cert_dir, "efdi-ca-root.pem"), key_pem, chain_pem, now, urlopen)
            payload = verify(envelope, root_pem=root_pem, signers=(hooks["signers_for"](envelope) if "signers_for" in hooks else signers), target=name,
                             last_counter=int(state.get("counter", 0)), now=now)
            if payload["action"] != "intent":
                raise CommandError("not an intent")
            break
        except Exception as exc:  # noqa: BLE001 - try the next gateway
            payload, failure = None, exc
    if payload is None:
        raise failure if failure is not None else CommandError("no gateway address is known")
    new = apply_payload(payload, state, hooks, now)
    write_state(state_path, new)
    return new


def next_wait(failures: int, rng=random.random) -> float:
    """Jittered interval; after failures it doubles (up to an hour) so an unreachable gateway is not hammered."""
    base = min(MAX_BACKOFF_S, BASE_S * (2 ** min(failures, 5)))
    return base * (0.8 + 0.4 * rng())


def loop(env: dict, root_pem: bytes, state_path: str, hooks: dict, signers: set[str], sleep=time.sleep, log=print) -> None:
    failures = 0
    sleep(random.uniform(10, 60))
    while True:
        try:
            result = run_once(env, root_pem, state_path, hooks, signers)
            failures = 0
            if result.get("error"):
                log("intent-pull: not applied: {}".format(result["error"]))
        except Exception as exc:  # noqa: BLE001 - the pull must survive anything; the next round tries again
            failures += 1
            log("intent-pull: {} ({})".format(type(exc).__name__, str(exc)[:120]))
        sleep(next_wait(failures))
