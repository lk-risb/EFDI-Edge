#!/usr/bin/env python3
"""Certificate of this router from a step-ca, over its HTTP interface: no step program or Docker needed. Runs on Linux, Windows and macOS.

  step_ca.py <CA URL> <SHA-256 of the root> <name> <folder>       asks for the one-time token (or EFDI_STEP_TOKEN), writes <name>-cert.pem, <name>-key.pem, efdi-ca-root.pem
  step_ca.py renew <root> <certificate> <key>                      when it is time: the next certificate, from an address of EFDI_RENEW_URLS (with a new key) or else from
                                                                    EFDI_STEP_CA_URL and EFDI_STEP_CA_URLS
"""
import datetime
import getpass
import http.client
import json
import os
import ssl
import subprocess
import sys
import time
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


WAIT_S = 60      # a CA restarts when an edge router is added or removed


class _Unreached(OSError):
    """No connection: nothing was sent, so asking again cannot use a one-time token twice."""


def _call(url: str, path: str, context: ssl.SSLContext, body: dict | None = None) -> dict:
    where = urlsplit(url)
    if where.scheme != "https":
        raise ValueError("the CA address must start with https://")
    connection = http.client.HTTPSConnection(where.hostname, where.port or 443, timeout=15, context=context)
    try:
        try:
            connection.connect()
        except ssl.SSLError:                         # a certificate that does not fit stays wrong
            raise
        except OSError as exc:
            raise _Unreached(str(exc)) from None
        connection.request("POST" if body is not None else "GET", path, json.dumps(body) if body is not None else None, {"Content-Type": "application/json"})
        response = connection.getresponse()
        text = response.read(1 << 20)
    except http.client.HTTPException as exc:         # no CA at that address: the next one may answer
        raise OSError("no usable answer ({})".format(type(exc).__name__)) from None
    finally:
        connection.close()
    if response.status not in (200, 201):
        raise ValueError("the CA refused the request (HTTP {}): the token is used, expired or for another name, or the certificate is revoked or has ended".format(response.status))
    return json.loads(text)


def _call_when_there(url: str, path: str, context: ssl.SSLContext, body: dict | None = None) -> dict:
    """_call, waiting up to WAIT_S for a CA that cannot be reached. A CA that answered, or got the request, is not asked again."""
    end = time.monotonic() + WAIT_S
    while True:
        try:
            return _call(url, path, context, body)
        except _Unreached as exc:
            if time.monotonic() + 2 > end:
                raise
            print("CA {} is not there yet ({}), trying again".format(url, exc), flush=True)
            time.sleep(2)


def _chain(answer: dict, key) -> str:
    """The new certificate and those above it; ValueError when the answer holds no certificate for this key."""
    try:
        text = "".join(answer.get("certChain") or [answer["crt"], answer.get("ca", "")])
        if x509.load_pem_x509_certificates(text.encode())[0].public_key() == key:
            return text
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    raise ValueError("the CA answered without a certificate for this router")


def _write(path: Path, text: str, secret: bool = False) -> None:
    """In one step: a stop in between leaves the old file."""
    fresh = path.with_name(path.name + ".new")
    fresh.unlink(missing_ok=True)
    with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600 if secret else 0o644), "w", newline="\n") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())      # else a power cut can leave it empty
    fresh.chmod(0o600 if secret else 0o644)          # whatever the umask: the router reads its certificate as another user
    if secret and sys.platform == "win32":           # the mode above means nothing there: only this user, the system and the administrators
        subprocess.run(["icacls", str(fresh), "/inheritance:r", "/grant:r", getpass.getuser() + ":F", "*S-1-5-18:F", "*S-1-5-32-544:F"], check=True, capture_output=True)
    os.replace(fresh, path)


def check(root: Path, cert: Path, key: Path, name: str) -> x509.Certificate:
    """The three files fit together, the certificate is this router's and is valid now; ValueError with the reason if not."""
    try:
        chain = x509.load_pem_x509_certificates(cert.read_bytes())
        roots = x509.load_pem_x509_certificates(root.read_bytes())
        secret = serialization.load_pem_private_key(key.read_bytes(), None)
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError("no usable certificate: {}".format(exc)) from None
    leaf = chain[0]
    names = [a.value for a in leaf.subject.get_attributes_for_oid(NameOID.COMMON_NAME)]
    if names != [name]:
        raise ValueError("the certificate is for {}, not for {}".format(", ".join(map(str, names)), name))
    if leaf.public_key() != secret.public_key():
        raise ValueError("the key does not belong to the certificate")
    for i, issued in enumerate(chain):
        for issuer in chain[i + 1:i + 2] + roots:
            try:
                issued.verify_directly_issued_by(issuer)
                break
            except (ValueError, TypeError, InvalidSignature):
                continue
        else:
            raise ValueError("the certificate does not come from this CA root")
        if issuer in roots:
            break
    else:
        raise ValueError("the certificate does not come from this CA root")
    if not leaf.not_valid_before_utc <= datetime.datetime.now(datetime.UTC) < leaf.not_valid_after_utc:
        raise ValueError("the certificate is valid from {} to {}: check the clock, or get a new one".format(leaf.not_valid_before_utc, leaf.not_valid_after_utc))
    return leaf


def request(url: str, fingerprint: str, token: str, name: str, folder: Path) -> None:
    """The key is made here and never leaves this machine."""
    fingerprint = fingerprint.lower().replace(":", "")
    blind = ssl.create_default_context()
    blind.check_hostname, blind.verify_mode = False, ssl.CERT_NONE       # nothing is trusted yet: the root counts only when it has the fingerprint
    try:
        root = _call_when_there(url, "/root/" + fingerprint, blind)["ca"]
        if x509.load_pem_x509_certificate(root.encode()).fingerprint(hashes.SHA256()).hex() != fingerprint:
            raise ValueError
    except (ValueError, KeyError):
        raise ValueError("this CA has no root with that fingerprint") from None
    key = ec.generate_private_key(ec.SECP256R1())
    wanted = (x509.CertificateSigningRequestBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
              .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), False).sign(key, hashes.SHA256()))
    answer = _call_when_there(url, "/1.0/sign", ssl.create_default_context(cadata=root), {"csr": wanted.public_bytes(serialization.Encoding.PEM).decode(), "ott": token})
    chain = _chain(answer, key.public_key())
    folder.mkdir(parents=True, exist_ok=True)
    _write(folder / "efdi-ca-root.pem", root)
    _write(folder / (name + "-key.pem"),
           key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode(), secret=True)
    _write(folder / (name + "-cert.pem"), chain)
    check(folder / "efdi-ca-root.pem", folder / (name + "-cert.pem"), folder / (name + "-key.pem"), name)


def gateway_above(url: str, root: Path) -> tuple[str, str] | None:
    """(root of the gateways, who may sign a release) as the CA of a T2 shows them; None when it shows no root but its own (`root`).
    ValueError: what it shows is not one root certificate."""
    context = ssl.create_default_context(cafile=str(root))
    own = x509.load_pem_x509_certificate(root.read_bytes())
    try:
        others = [c for c in map(x509.load_pem_x509_certificate, (text.encode() for text in _call(url, "/1.0/federation", context)["crts"])) if c != own]
        if not others:
            return None
        found, = others
        found.verify_directly_issued_by(found)
        if not found.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError, InvalidSignature, x509.ExtensionNotFound):
        raise ValueError("the CA of the T2 does not show exactly one root for the gateways") from None
    shown = [(p.get("options") or {}).get("x509", {}).get("templateData", {}).get("allowed_signers") for p in _call(url, "/1.0/provisioners", context)["provisioners"]]
    return found.public_bytes(serialization.Encoding.PEM).decode(), next(filter(None, shown), "")


def _fresh(leaf: x509.Certificate, before: str = "", now: float | None = None) -> bool:
    """More than `before` seconds are left; empty: more than a third of its life, as step counts."""
    start, end = leaf.not_valid_before_utc.timestamp(), leaf.not_valid_after_utc.timestamp()
    return (now or datetime.datetime.now().timestamp()) < end - float(before or (end - start) / 3)


def renew(urls: list[str], root: Path, cert: Path, key: Path, before: str = "", now: float | None = None) -> bool:
    """A new certificate for the same key when it is time (_fresh). False = still fresh. ValueError: no CA gave one."""
    leaf = x509.load_pem_x509_certificates(cert.read_bytes())[0]
    if _fresh(leaf, before, now):
        return False
    context = ssl.create_default_context(cafile=str(root))
    context.load_cert_chain(cert, key)
    for url in urls:
        try:
            answer = _call(url, "/1.0/renew", context, {})
        except OSError as exc:                       # this CA does not answer: ask the next one. A refusal is final
            print("CA {}: {}".format(url, exc), flush=True)
            continue
        _write(cert, _chain(answer, leaf.public_key()))
        return True
    raise ValueError("no CA answered")


def renew_at(urls: list[str], root: Path, cert: Path, key: Path, before: str = "") -> bool:
    """renew() for a router that may not reach a CA: an efdi-join service knows it by its address and signs a new key, also when the old certificate ended.
    The old files stay until the new ones are here and pass check()."""
    leaf = x509.load_pem_x509_certificates(cert.read_bytes())[0]
    name = leaf.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
    next_cert, next_key = (path.with_name(path.name + ".next") for path in (cert, key))
    if next_cert.exists():      # it stopped here once: was the new key in place already?
        try:
            check(root, next_cert, key, name)
        except ValueError:
            next_cert.unlink()
        else:
            os.replace(next_cert, cert)
            return True
    if _fresh(leaf, before):
        return False
    secret = ec.generate_private_key(ec.SECP256R1())
    wanted = x509.CertificateSigningRequestBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])).sign(secret, hashes.SHA256())
    _write(next_key, secret.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode(), secret=True)
    straight = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for url in urls:
        try:
            with straight.open(url + "/certificate", wanted.public_bytes(serialization.Encoding.PEM), timeout=30) as answer:
                text = answer.read(1 << 20).decode()
            _write(next_cert, json.loads(text)["chain"] if text.startswith("{") else text)
            check(root, next_cert, next_key, name)
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as exc:
            print("{}: {}".format(url, exc), flush=True)
            continue
        os.replace(next_key, key)
        os.replace(next_cert, cert)
        return True
    next_key.unlink()
    next_cert.unlink(missing_ok=True)
    raise ValueError("no address gave a certificate")


def renew_with(settings: Mapping[str, str], root: Path, cert: Path, key: Path) -> bool:
    """renew_at() or renew(), as the router's settings say."""
    before = settings.get("EFDI_STEP_RENEW_BEFORE_SECONDS", "")
    if settings.get("EFDI_RENEW_URLS"):
        return renew_at(settings["EFDI_RENEW_URLS"].split(), root, cert, key, before)
    return renew([settings["EFDI_STEP_CA_URL"], *settings.get("EFDI_STEP_CA_URLS", "").split()], root, cert, key, before)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "renew":
        try:
            renew_with(os.environ, *map(Path, sys.argv[2:]))
        except (ValueError, OSError) as exc:
            sys.exit("no certificate: {}".format(exc))
        sys.exit()
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    try:
        request(sys.argv[1], sys.argv[2], os.environ.pop("EFDI_STEP_TOKEN", "") or getpass.getpass("One-time token of the CA: "), sys.argv[3], Path(sys.argv[4]))
    except (ValueError, OSError) as exc:
        sys.exit("no certificate: {}".format(exc))
    print("certificate for {} written to {}".format(sys.argv[3], sys.argv[4]))
