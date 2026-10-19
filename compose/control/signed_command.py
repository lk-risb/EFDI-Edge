"""Signed commands for an EFDI-Edge router: the gateway signs, the router verifies. The same file is in both repos.

A command is {"payload": {...}, "signature": <base64>, "chain": <PEM: the signer's certificate, then its intermediates>}. The router accepts it
only if all of these hold:
  * the chain leads to a CA root the router trusts (efdi-ca-root.pem), and the signer's certificate is valid now;
  * the certificate names one of the signers the router was told to obey (its CN or a DNS name in it);
  * the signature over the canonical JSON of the payload is valid under that certificate's key (EC, RSA or Ed25519);
  * the payload is for this router (target), is fresh (issued_at within MAX_AGE_S) and carries a counter higher than the last one accepted,
    so a recorded command cannot be replayed.
Nothing here executes anything: callers map an accepted payload's action to a fixed set of operations.
"""

from __future__ import annotations

import base64
import json
import time

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed448, ed25519, padding, rsa
from cryptography.x509.oid import NameOID
from cryptography.x509.verification import PolicyBuilder, Store, VerificationError

MAX_AGE_S = 300
MAX_BYTES = 32 * 1024


class CommandError(Exception):
    """The command is refused. The message says why and is safe to return to the sender."""


def canonical(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def sign(payload: dict, key_pem: bytes, chain_pem: bytes) -> dict:
    key = serialization.load_pem_private_key(key_pem, None)
    data = canonical(payload)
    if isinstance(key, ec.EllipticCurvePrivateKey):
        signature = key.sign(data, ec.ECDSA(hashes.SHA256()))
    elif isinstance(key, rsa.RSAPrivateKey):
        signature = key.sign(data, padding.PKCS1v15(), hashes.SHA256())
    elif isinstance(key, (ed25519.Ed25519PrivateKey, ed448.Ed448PrivateKey)):
        signature = key.sign(data)
    else:
        raise CommandError("unsupported signing key type")
    return {"payload": payload, "signature": base64.b64encode(signature).decode(), "chain": chain_pem.decode()}


def _names(certificate: x509.Certificate) -> set[str]:
    names = {attribute.value for attribute in certificate.subject.get_attributes_for_oid(NameOID.COMMON_NAME)}
    try:
        san = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        names.update(san.get_values_for_type(x509.DNSName))
    except x509.ExtensionNotFound:
        pass
    return names


def _check_signature(certificate: x509.Certificate, signature: bytes, data: bytes) -> None:
    public = certificate.public_key()
    try:
        if isinstance(public, ec.EllipticCurvePublicKey):
            public.verify(signature, data, ec.ECDSA(hashes.SHA256()))
        elif isinstance(public, rsa.RSAPublicKey):
            public.verify(signature, data, padding.PKCS1v15(), hashes.SHA256())
        elif isinstance(public, (ed25519.Ed25519PublicKey, ed448.Ed448PublicKey)):
            public.verify(signature, data)
        else:
            raise CommandError("unsupported signer key type")
    except InvalidSignature as exc:
        raise CommandError("signature does not match") from exc


def verify(envelope: bytes | dict, *, root_pem: bytes, signers: set[str], target: str, last_counter: int, now: float | None = None) -> dict:
    """The payload of a command that passed every check above, else CommandError."""
    now = time.time() if now is None else now
    if isinstance(envelope, (bytes, bytearray)):
        if len(envelope) > MAX_BYTES:
            raise CommandError("command too large")
        try:
            envelope = json.loads(envelope)
        except ValueError as exc:
            raise CommandError("not JSON") from exc
    if not isinstance(envelope, dict) or not all(isinstance(envelope.get(k), t) for k, t in (("payload", dict), ("signature", str), ("chain", str))):
        raise CommandError("not a signed command")
    payload = envelope["payload"]
    try:
        certificates = x509.load_pem_x509_certificates(envelope["chain"].encode())
        roots = x509.load_pem_x509_certificates(root_pem)
        signature = base64.b64decode(envelope["signature"], validate=True)
    except ValueError as exc:
        raise CommandError("unreadable certificate or signature") from exc
    if not certificates or not roots:
        raise CommandError("no certificate")
    leaf = certificates[0]
    try:
        PolicyBuilder().store(Store(roots)).time(_datetime(now)).build_client_verifier().verify(leaf, certificates[1:])
    except (VerificationError, ValueError) as exc:
        raise CommandError("signer's certificate does not chain to a trusted root, or is not valid now") from exc
    if not _names(leaf) & set(signers):
        raise CommandError("signer is not one this router obeys")
    _check_signature(leaf, signature, canonical(payload))
    if payload.get("target") != target:
        raise CommandError("command is for another router")
    issued_at, counter = payload.get("issued_at"), payload.get("counter")
    if isinstance(issued_at, bool) or not isinstance(issued_at, (int, float)) or abs(now - issued_at) > MAX_AGE_S:
        raise CommandError("command is stale or from the future (check both clocks)")
    if isinstance(counter, bool) or not isinstance(counter, int) or counter <= last_counter:
        raise CommandError("command was already used or is out of order")
    if not isinstance(payload.get("action"), str):
        raise CommandError("no action")
    return payload


def _datetime(epoch: float):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, timezone.utc)
