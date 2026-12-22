"""Signed commands: the gateway signs, the router verifies; every refusal path."""

import datetime
import pathlib
import sys

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "compose" / "control"))

import signed_command as sc  # noqa: E402

NOW = 1_800_000_000.0
TARGET = "XX/UNIT/SITE-A-EDGE"


def make(name, issuer=None, issuer_key=None, ca=False, days=1):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    start = datetime.datetime.fromtimestamp(NOW, datetime.timezone.utc) - datetime.timedelta(hours=1)
    builder = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(issuer.subject if issuer else subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(start).not_valid_after(start + datetime.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key((issuer_key or key).public_key()), critical=False)
        .add_extension(x509.KeyUsage(digital_signature=not ca, content_commitment=False, key_encipherment=False, data_encipherment=False,
                                     key_agreement=False, key_cert_sign=ca, crl_sign=ca, encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
    )
    if not ca:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
    return builder.sign(issuer_key or key, hashes.SHA256()), key


def pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM)


def key_pem(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


@pytest.fixture()
def pki():
    root, root_key = make("Root", ca=True, days=30)
    inter, inter_key = make("Intermediate", root, root_key, ca=True, days=30)
    leaf, leaf_key = make("gateway1", inter, inter_key)
    return {"root": pem(root), "chain": pem(leaf) + pem(inter), "key": key_pem(leaf_key), "inter_key": inter_key, "inter": inter}


def payload(**overrides):
    base = {"action": "status", "args": {}, "target": TARGET, "issued_at": NOW, "counter": 10}
    base.update(overrides)
    return base


def ok(pki, envelope, **overrides):
    arguments = {"root_pem": pki["root"], "signers": {"gateway1"}, "target": TARGET, "last_counter": 9, "now": NOW}
    arguments.update(overrides)
    return sc.verify(envelope, **arguments)


def test_a_command_signed_by_the_gateway_is_accepted(pki):
    envelope = sc.sign(payload(), pki["key"], pki["chain"])
    assert ok(pki, envelope)["action"] == "status"
    import json
    assert ok(pki, json.dumps(envelope).encode())["counter"] == 10          # as it arrives over Zenoh


@pytest.mark.parametrize("override, expect", [
    ({"signers": {"someone_else"}}, "not one this router obeys"),
    ({"target": "other/root"}, "another router"),
    ({"last_counter": 10}, "already used"),
    ({"now": NOW + 400}, "stale"),
    ({"now": NOW - 400}, "stale"),
])
def test_refusals(pki, override, expect):
    envelope = sc.sign(payload(), pki["key"], pki["chain"])
    with pytest.raises(sc.CommandError, match=expect):
        ok(pki, envelope, **override)


def test_a_tampered_payload_is_refused(pki):
    envelope = sc.sign(payload(), pki["key"], pki["chain"])
    envelope["payload"]["action"] = "update"
    with pytest.raises(sc.CommandError, match="signature"):
        ok(pki, envelope)


def test_a_certificate_from_another_ca_is_refused(pki):
    other_root, other_key = make("Other root", ca=True, days=30)
    leaf, leaf_key = make("gateway1", other_root, other_key)
    envelope = sc.sign(payload(), key_pem(leaf_key), pem(leaf))
    with pytest.raises(sc.CommandError, match="chain"):
        ok(pki, envelope)


def test_a_missing_intermediate_or_an_expired_certificate_is_refused(pki):
    envelope = sc.sign(payload(), pki["key"], pki["chain"].split(b"-----END CERTIFICATE-----\n")[0] + b"-----END CERTIFICATE-----\n")
    with pytest.raises(sc.CommandError, match="chain"):
        ok(pki, envelope)
    envelope = sc.sign(payload(), pki["key"], pki["chain"])
    with pytest.raises(sc.CommandError, match="chain"):
        ok(pki, envelope, now=NOW + 40 * 86400, )


@pytest.mark.parametrize("junk", [b"", b"nope", b"[]", b'{"payload": 1}', b"x" * (sc.MAX_BYTES + 1)])
def test_garbage_is_refused(pki, junk):
    with pytest.raises(sc.CommandError):
        ok(pki, junk)


def test_edge_control_runs_status_and_rejects_replay(pki, tmp_path, monkeypatch):
    import edge_control as ec
    monkeypatch.setattr(ec, "STATE", str(tmp_path))
    monkeypatch.setattr(ec, "COUNTER_FILE", str(tmp_path / "c"))
    monkeypatch.setattr(ec, "PID_DIR", str(tmp_path / "pids"))
    monkeypatch.setattr(ec, "SLOT", TARGET)
    monkeypatch.setattr(ec, "SIGNERS", {"gateway1"})
    import json
    raw = json.dumps(sc.sign(payload(), pki["key"], pki["chain"])).encode()
    first = ec.handle(raw, pki["root"], now=NOW)
    assert first["ok"] and first["action"] == "status"
    assert "refused" in ec.handle(raw, pki["root"], now=NOW)                 # same counter again
    bad = json.dumps(sc.sign(payload(action="restart", args={"service": "zenoh"}, counter=11), pki["key"], pki["chain"])).encode()
    assert not ec.handle(bad, pki["root"], now=NOW)["ok"]                    # zenoh is not restartable
    shell = json.dumps(sc.sign(payload(action="rm", counter=12), pki["key"], pki["chain"])).encode()
    assert "unknown action" in ec.handle(shell, pki["root"], now=NOW)["error"]


def test_presence_tokens_sit_under_the_full_topic_root(monkeypatch):
    monkeypatch.setenv("PARTNER_NAMESPACE", "SITE-A-EDGE")
    monkeypatch.setenv("NAMESPACE_PREFIX", "XX/UNIT")
    import importlib
    import namespace_prefix
    importlib.reload(namespace_prefix)
    sys.path.insert(0, str(ROOT / "compose"))
    import presence
    importlib.reload(presence)
    assert presence.SLOT == "XX/UNIT/SITE-A-EDGE"
