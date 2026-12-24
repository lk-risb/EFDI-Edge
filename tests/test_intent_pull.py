"""The router's intent pull: verifies the gateway's signed document, applies settings once, starts a release or rollback without retrying a failed one."""

import datetime
import json
import pathlib
import sys

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "compose" / "control"))
import intent_pull as ip  # noqa: E402
from signed_command import CommandError, sign  # noqa: E402

NOW = 1_800_000_000.0
NAME = "SITE-A-01-edge"


def _name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _ca():
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (x509.CertificateBuilder().subject_name(_name("Root")).issuer_name(_name("Root")).public_key(key.public_key()).serial_number(1)
            .not_valid_before(datetime.datetime.fromtimestamp(NOW - 86400, datetime.timezone.utc))
            .not_valid_after(datetime.datetime.fromtimestamp(NOW + 86400, datetime.timezone.utc))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False).sign(key, hashes.SHA256()))
    return key, cert


def _leaf(ca_key, ca_cert, cn):
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (x509.CertificateBuilder().subject_name(_name(cn)).issuer_name(ca_cert.subject).public_key(key.public_key()).serial_number(2)
            .not_valid_before(datetime.datetime.fromtimestamp(NOW - 3600, datetime.timezone.utc))
            .not_valid_after(datetime.datetime.fromtimestamp(NOW + 3600, datetime.timezone.utc))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(cn)]), critical=False)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False).sign(ca_key, hashes.SHA256()))
    return (key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), cert.public_bytes(serialization.Encoding.PEM))


class Hooks:
    def __init__(self, version="v1", busy=False, last=None, settings_ok=True):
        self.calls, self._version, self._busy, self._last, self._ok = [], version, busy, last or {}, settings_ok

    def table(self):
        return {"apply_settings": self.apply_settings, "restart": lambda s: self.calls.append(("restart", s)), "update": lambda a: self.calls.append(("update", a)),
                "version": lambda: self._version, "update_busy": lambda: self._busy, "last_update": lambda: self._last}

    def apply_settings(self, settings):
        self.calls.append(("settings", settings))
        return {"ok": True, "restart": ["edge-udp-ingress"]} if self._ok else {"ok": False, "error": "not allowed or not valid: X"}


def payload(version=3, release=None, rollback=False, settings=None, counter=10):
    return {"version": version, "release": release, "rollback": rollback, "settings": settings if settings is not None else {"EDGE_BUFFER_SAMPLES": "500"}, "counter": counter}


def test_settings_apply_once_and_restart_the_services_they_name():
    h = Hooks()
    state = ip.apply_payload(payload(), {"version": 2}, h.table(), NOW)
    assert state["version"] == 3 and state["error"] is None and h.calls == [("settings", {"EDGE_BUFFER_SAMPLES": "500"}), ("restart", "edge-udp-ingress")]
    h2 = Hooks()
    again = ip.apply_payload(payload(), state, h2.table(), NOW)                       # the same version again: nothing to do
    assert again["version"] == 3 and h2.calls == []


def test_refused_settings_keep_the_old_version_and_report_why():
    h = Hooks(settings_ok=False)
    state = ip.apply_payload(payload(), {"version": 2}, h.table(), NOW)
    assert state["version"] == 2 and "not allowed" in state["error"] and h.calls == [("settings", {"EDGE_BUFFER_SAMPLES": "500"})]


def test_a_release_starts_one_update_but_not_while_one_runs_nor_after_it_failed():
    h = Hooks(version="v1")
    state = ip.apply_payload(payload(1, release="v2", settings={}), {"version": 1}, h.table(), NOW)
    assert h.calls == [("update", {"to": "v2"})] and state["update_requested"] == "v2"
    for hooks in (Hooks(version="v2"), Hooks(busy=True), Hooks(last={"state": "done", "rc": 3, "to": "v2"})):
        ip.apply_payload(payload(1, release="v2", settings={}), {"version": 1}, hooks.table(), NOW)
        assert hooks.calls == []


def test_a_rollback_is_started_once_per_intent_version():
    h = Hooks()
    state = ip.apply_payload(payload(4, rollback=True, settings={}), {"version": 4}, h.table(), NOW)
    assert h.calls == [("update", {"rollback": True})] and state["rollback_for"] == 4
    h2 = Hooks()
    ip.apply_payload(payload(4, rollback=True, settings={}), state, h2.table(), NOW)
    assert h2.calls == []


def test_run_once_checks_the_gateways_signature_and_refuses_a_forged_or_replayed_document(tmp_path):
    ca_key, ca_cert = _ca()
    root = ca_cert.public_bytes(serialization.Encoding.PEM)
    r_key, r_chain = _leaf(ca_key, ca_cert, NAME)
    (tmp_path / f"{NAME}-key.pem").write_bytes(r_key)
    (tmp_path / f"{NAME}-cert.pem").write_bytes(r_chain)
    (tmp_path / "efdi-ca-root.pem").write_bytes(root)
    g_key, g_chain = _leaf(ca_key, ca_cert, "gateway1")
    env = {"PARTNER_NAMESPACE": NAME, "EFDI_CERT_DIR": str(tmp_path), "GATEWAY_WEBUI_URL": "https://gw.example.test"}
    state_path = str(tmp_path / "intent-applied.json")

    def served(doc):
        class R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return json.dumps(doc).encode()
        return lambda request, timeout: R()

    def gateway_doc(counter, signer=(g_key, g_chain), target=NAME):
        return sign({"action": "intent", "target": target, "issued_at": NOW, "counter": counter, "version": 3, "settings": {"A": "1"}, "release": None, "rollback": False}, *signer)

    h = Hooks()
    out = ip.run_once(env, root, state_path, h.table(), {"gateway1"}, NOW, served(gateway_doc(100)))
    assert out["version"] == 3 and ip.read_state(state_path)["counter"] == 100
    with pytest.raises(CommandError):
        ip.run_once(env, root, state_path, Hooks().table(), {"gateway1"}, NOW, served(gateway_doc(100)))      # replay
    with pytest.raises(CommandError):
        ip.run_once(env, root, state_path, Hooks().table(), {"gateway1"}, NOW, served(gateway_doc(101, target="OTHER-edge")))   # for another router
    other_key, other_ca = _ca()
    with pytest.raises(CommandError):
        ip.run_once(env, root, state_path, Hooks().table(), {"gateway1"}, NOW, served(gateway_doc(102, signer=_leaf(other_key, other_ca, "gateway1"))))   # not our CA
    with pytest.raises(CommandError):
        ip.run_once(env, root, state_path, Hooks().table(), {"someone-else"}, NOW, served(gateway_doc(103)))        # not a signer this router obeys


def test_plain_http_is_refused_and_failures_back_off():
    with pytest.raises(ValueError):
        ip.fetch("http://gw.example.test", "/x", b"k", b"c", NOW)
    assert ip.next_wait(0, rng=lambda: 0.5) == pytest.approx(300) and ip.next_wait(3, rng=lambda: 0.5) == pytest.approx(2400)
    assert ip.next_wait(10, rng=lambda: 0.5) == pytest.approx(ip.MAX_BACKOFF_S)


def test_a_new_gateway_with_a_gateway_certificate_is_obeyed_without_being_known_by_name(monkeypatch):
    """Every old gateway lost, a new one stood up: the router must not be locked out. Role (a gateway<N> name from our CA), not a remembered name."""
    import edge_control as edge
    from signed_command import sign
    ca_key, ca_cert = _ca()
    root = ca_cert.public_bytes(serialization.Encoding.PEM)
    monkeypatch.setattr(edge, "read_counter", lambda: 0)
    monkeypatch.setattr(edge, "write_counter", lambda n: None)
    monkeypatch.setattr(edge, "execute", lambda payload: {"ok": True})
    order = {"action": "status", "target": edge.SLOT, "issued_at": NOW, "counter": 7}

    def answer(cn, signing_ca=(ca_key, ca_cert)):
        key, chain = _leaf(signing_ca[0], signing_ca[1], cn)
        return edge.handle(json.dumps(sign(order, key, chain)).encode(), root, now=NOW)

    assert "gateway9" not in edge.SIGNERS
    assert answer("gateway9")["ok"] is True
    assert "refused" in answer("some-other-edge") and "refused" in answer("gatewayish")
    assert "refused" in answer("gateway9-router1") and "refused" in answer("gateway9-policy1")   # a gateway's other certificates
    assert "refused" in answer("old-style-gateway")                       # the -gateway suffix no longer counts
    assert "refused" in answer("gateway7", _ca())                         # the right name from another CA is not ours


def test_a_router_that_was_off_when_it_was_removed_is_held_at_its_next_pull():
    done = []
    state = ip.apply_payload({"counter": 5, "version": 9, "hold": True, "settings": {"A": "1"}, "release": "v9"}, {"version": 2}, {"hold": lambda: done.append("held")}, 100.0)
    assert done == ["held"] and state["counter"] == 5 and state["version"] == 2 and "removed" in state["error"]
