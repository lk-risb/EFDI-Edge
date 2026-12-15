"""scripts/crl_config.py: an edge router's config gets transport.link.tls.revocation_list only while a non-empty crl.pem exists (zenohd
1.10.2-pq-crl does not start when the file is missing), at the path the router itself reads (the folder of root_ca_certificate)."""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "crl_config.py"
TEMPLATE = ROOT / "examples" / "zenoh-router.json5.tmpl"

TLS = """  transport: {
    link: {
      tls: {
        listen_certificate: "/etc/zenoh/tls/router-cert.pem",
        root_ca_certificate: "/etc/zenoh/tls/ca-root.pem",
        enable_mtls: true,
        close_link_on_expiration: true,
      },
    },
  },
"""


def run(config, crl=None):
    args = [sys.executable, str(SCRIPT), str(config)] + (["--crl", str(crl)] if crl else [])
    return subprocess.run(args, capture_output=True, text=True, timeout=30)


def setup(tmp_path, crl_text=None, text=TLS):
    zenoh = tmp_path / "zenoh"
    (zenoh / "tls").mkdir(parents=True)
    config = zenoh / "config.json5"
    config.write_text("{\n" + text + "}\n")
    if crl_text is not None:
        (zenoh / "tls" / "crl.pem").write_text(crl_text)
    return config


def test_a_fetched_crl_is_added_at_the_routers_own_path(tmp_path):
    config = setup(tmp_path, "-----BEGIN X509 CRL-----\nx\n-----END X509 CRL-----\n")
    result = run(config)
    assert result.returncode == 10, result.stdout + result.stderr
    text = config.read_text()
    assert '        revocation_list: "/etc/zenoh/tls/crl.pem",\n' in text       # the container path, same indent as its block
    assert text.index("close_link_on_expiration") < text.index("revocation_list")
    assert list(config.parent.glob("config.json5.bak-crl-*"))                     # the previous config is kept
    assert run(config).returncode == 0                                            # idempotent
    assert config.read_text().count("revocation_list") == 1


def test_a_native_router_gets_its_host_path(tmp_path):
    native = TLS.replace("/etc/zenoh/tls/", "/edge/state/zenoh/tls/")
    config = setup(tmp_path, "crl", native)
    assert run(config).returncode == 10
    assert 'revocation_list: "/edge/state/zenoh/tls/crl.pem",' in config.read_text()


def test_no_crl_file_means_no_revocation_list(tmp_path):
    config = setup(tmp_path)
    assert run(config).returncode == 0
    assert "revocation_list" not in config.read_text()


def test_the_line_goes_when_the_crl_file_goes_or_is_empty(tmp_path):
    config = setup(tmp_path, "crl")
    assert run(config).returncode == 10
    (config.parent / "tls" / "crl.pem").write_text("")
    assert run(config).returncode == 10                                           # an empty file would stop zenohd too
    assert "revocation_list" not in config.read_text()


def test_a_config_without_a_tls_block_is_an_error(tmp_path):
    config = setup(tmp_path, "crl", "  mode: \"router\",\n")
    assert run(config).returncode == 2


def test_the_rendered_template_has_the_anchor_the_patch_uses():
    text = TEMPLATE.read_text()
    assert "root_ca_certificate:" in text and "close_link_on_expiration: true," in text
