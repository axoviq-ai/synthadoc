# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Helpers for tests that need a real certificate or a real TLS server.

One home, so the serve, CLI, cross-wiki and Docker tests share them. Needs the
``cryptography`` package (a dev dependency); tests importing this module skip without it.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import ipaddress
import socket
import threading
import time
from pathlib import Path
from typing import Iterator, Optional

import pytest

pytest.importorskip("cryptography")

from cryptography import x509                                            # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization         # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa                # noqa: E402
from cryptography.x509.oid import NameOID                                # noqa: E402


def _name(common: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])


def _san(names) -> x509.SubjectAlternativeName:
    entries = []
    for n in names:
        try:
            entries.append(x509.IPAddress(ipaddress.ip_address(n)))
        except ValueError:
            entries.append(x509.DNSName(n))
    return x509.SubjectAlternativeName(entries)


def _build(subject: str, issuer: str, public_key, signing_key, names, days: int, ca: bool):
    now = dt.datetime.now(dt.timezone.utc)
    not_after = now + dt.timedelta(days=days)
    not_before = min(now, not_after) - dt.timedelta(days=1)   # never after the end date
    builder = (x509.CertificateBuilder().subject_name(_name(subject)).issuer_name(_name(issuer))
               .public_key(public_key).serial_number(x509.random_serial_number())
               .not_valid_before(not_before).not_valid_after(not_after)
               .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
    if names:
        builder = builder.add_extension(_san(names), critical=False)
    return builder.sign(signing_key, hashes.SHA256())


def make_tls_pair(directory: Path, *, names=("localhost", "127.0.0.1"), days: int = 90,
                  key_password: Optional[bytes] = None, chain: bool = False,
                  key_mode: int = 0o600) -> tuple[Path, Path]:
    """Write ``cert.pem`` and ``key.pem`` into *directory* and return their paths.

    ``chain=True`` puts the leaf and then a throwaway intermediate in the certificate file, the
    shape of a Let's Encrypt ``fullchain.pem``. A negative *days* gives an expired certificate.
    """
    directory.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    issuer_key = rsa.generate_private_key(public_exponent=65537, key_size=2048) if chain else key
    issuer_name = "Test Intermediate" if chain else "synthadoc test"
    leaf = _build("synthadoc test", issuer_name, key.public_key(), issuer_key, names, days, ca=False)
    pem = leaf.public_bytes(serialization.Encoding.PEM)
    if chain:
        inter = _build("Test Intermediate", "Test Intermediate", issuer_key.public_key(),
                       issuer_key, (), max(days, 1), ca=True)
        pem += inter.public_bytes(serialization.Encoding.PEM)
    encryption = (serialization.BestAvailableEncryption(key_password) if key_password
                  else serialization.NoEncryption())
    key_pem = key.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.PKCS8, encryption)
    cert_path, key_path = directory / "cert.pem", directory / "key.pem"
    cert_path.write_bytes(pem)
    key_path.write_bytes(key_pem)
    try:
        key_path.chmod(key_mode)
    except OSError:
        pass
    return cert_path, key_path


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def serve_in_thread(app, *, cert: Optional[Path] = None,
                    key: Optional[Path] = None) -> Iterator[int]:
    """Run *app* on a free ``127.0.0.1`` port in a background thread, over TLS when *cert* and
    *key* are given. Yields the port once the server accepts connections; stops it on exit."""
    import uvicorn
    from synthadoc.auth.tls import SERVER_CIPHERS      # what `serve` itself sets
    port = free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", log_config=None,
                            proxy_headers=False,
                            ssl_certfile=str(cert) if cert else None,
                            ssl_keyfile=str(key) if key else None,
                            **({"ssl_ciphers": SERVER_CIPHERS} if cert else {}))
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError("test server did not start")
        time.sleep(0.02)
    try:
        yield port
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def _hello_extensions() -> bytes:
    """The extensions a real client sends: groups, point formats and signature algorithms. Without
    them a modern server may close the connection even for a version it accepts."""
    import struct

    def ext(kind: int, data: bytes) -> bytes:
        return struct.pack(">HH", kind, len(data)) + data
    groups = ext(10, struct.pack(">H", 4) + struct.pack(">HH", 0x0017, 0x0018))      # secp256r1, secp384r1
    points = ext(11, b"\x01\x00")                                                    # uncompressed
    sigs = ext(13, struct.pack(">H", 8) + struct.pack(">HHHH", 0x0804, 0x0805, 0x0401, 0x0403))
    block = groups + points + sigs
    return struct.pack(">H", len(block)) + block


def tls11_hello_answer(port: int, host: str = "127.0.0.1", version: bytes = b"\x03\x02") -> bytes:
    """Send a TLS 1.1 ClientHello written by hand and return what the server answers first
    (``b""`` when it just closes). Built from bytes so no client is configured to allow an
    old protocol version. A server that accepts TLS 1.1 answers with a ServerHello (record
    type 0x16); one that refuses it answers with an alert (0x15) or closes."""
    import os
    import struct
    body = (version + os.urandom(32) + b"\x00"            # version 1.1, random, no session id
            + struct.pack(">H", 4) + b"\xc0\x2f\xc0\x13"      # ECDHE-RSA-AES128-GCM (1.2 only), ECDHE-RSA-AES128-CBC
            + b"\x01\x00"                                     # compression: none
            + _hello_extensions())
    handshake = b"\x01" + struct.pack(">I", len(body))[1:] + body
    record = b"\x16\x03\x01" + struct.pack(">H", len(handshake)) + handshake
    with socket.create_connection((host, port), timeout=5) as raw:
        raw.sendall(record)
        raw.settimeout(3)
        try:
            return raw.recv(4096)
        except (socket.timeout, ConnectionResetError, OSError):
            return b""
