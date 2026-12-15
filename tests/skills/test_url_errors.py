# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""The url skill behind a network that inspects TLS or resolves names only at its proxy."""
import pytest

pytest.importorskip("cryptography")

from tests.security.package.test_ssrf_tls import _make_ca, _pem  # noqa: E402


def _trusted_names(context) -> set:
    return {value for cert in context.get_ca_certs()
            for rdn in cert["subject"] for key, value in rdn if key == "commonName"}


def _ca_file(tmp_path):
    path = tmp_path / "ca.pem"
    path.write_bytes(_pem(_make_ca()[1]))
    return str(path)


def test_url_skill_trusts_the_ssl_cert_file(tmp_path, monkeypatch):
    from synthadoc.skills.url.scripts.main import _build_ssl_context
    monkeypatch.setenv("SSL_CERT_FILE", _ca_file(tmp_path))
    assert "test-ca" in _trusted_names(_build_ssl_context())


def test_url_skill_still_trusts_the_certifi_bundle(tmp_path, monkeypatch):
    import certifi
    from synthadoc.skills.url.scripts.main import _build_ssl_context
    bundle = _ca_file(tmp_path)
    monkeypatch.setattr(certifi, "where", lambda: bundle)
    assert "test-ca" in _trusted_names(_build_ssl_context())
