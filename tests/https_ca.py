"""A small CA with the HTTP interface of a step-ca: the root by its fingerprint, /1.0/sign with a token, /1.0/renew with the certificate itself."""
import http.server
import ipaddress
import json
import ssl
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

PEM = serialization.Encoding.PEM


def named(name):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])


def private(key):
    return key.private_bytes(PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


class CA:
    """A root and what it signs."""

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.root = self.sign(named("root"), self.key.public_key(), (-60, 60))

    def sign(self, subject, public, days):
        start, end = (datetime.now(timezone.utc) + timedelta(days=day) for day in days)
        is_root = subject == named("root")
        made = (x509.CertificateBuilder().subject_name(subject).issuer_name(named("root")).public_key(public).serial_number(x509.random_serial_number())
                .not_valid_before(start).not_valid_after(end).add_extension(x509.BasicConstraints(is_root, None), True)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(public), False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()), False)
                .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False))
        if is_root:
            made = made.add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
        return made.sign(self.key, hashes.SHA256())

    def serve(self, refuses=False):
        return Server(self, refuses)


class Server:
    """`asked` holds the paths, in order. `shown`: the roots it shows besides its own; `options`: what its provisioners say more."""

    def __init__(self, ca, refuses):
        self.asked, self.shown, self.options, rig = [], [], {}, self
        root = ca.root.public_bytes(PEM).decode()

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, code, body):
                text = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(text)))
                self.end_headers()
                self.wfile.write(text)

            def do_GET(self):
                rig.asked.append(self.path)
                self.answer(200, {"/root/" + ca.root.fingerprint(hashes.SHA256()).hex(): {"ca": root}, "/1.0/federation": {"crts": [*rig.shown, root]},
                                  "/1.0/provisioners": {"provisioners": [{"name": "a-edge", **rig.options}]}}.get(self.path, {}))

            def do_POST(self):
                rig.asked.append(self.path)
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if refuses:
                    return self.answer(401, {"message": "certificate has been revoked"})
                if self.path == "/1.0/sign":
                    wanted = x509.load_pem_x509_csr(body["csr"].encode())
                else:
                    wanted = x509.load_der_x509_certificate(self.connection.getpeercert(True))
                fresh = ca.sign(wanted.subject, wanted.public_key(), (0, 30)).public_bytes(PEM).decode()
                self.answer(201, {"crt": fresh, "ca": root, "certChain": [fresh]})

        key = ec.generate_private_key(ec.SECP256R1())
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        with tempfile.TemporaryDirectory() as folder:
            both = Path(folder, "both.pem")
            both.write_bytes(ca.sign(named("ca-host"), key.public_key(), (-1, 30)).public_bytes(PEM) + private(key))
            context.load_cert_chain(both)
        context.verify_mode = ssl.CERT_OPTIONAL
        context.load_verify_locations(cadata=root)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.url = f"https://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
