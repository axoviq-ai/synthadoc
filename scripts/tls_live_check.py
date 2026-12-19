# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Live check of built-in HTTPS (`[server] tls_cert` / `tls_key`).

Serves two throwaway wikis with sign-in on (own SYNTHADOC_HOME and ports; nothing of yours is
touched): one with a generated certificate for ``localhost``, one without. Prints what it
measured and exits 1 if any line fails. Stops only the servers it started.

    python scripts/tls_live_check.py [--port 17481]

Needs `pip install cryptography` (the development extra). No real keys: the servers only need
*some* value in the provider variables to start, and nothing here calls a model.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import warnings
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from tests.security.tls_fixtures import make_tls_pair  # noqa: E402

PW = "quiet lantern orbit seven"
FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  [{'ok' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail else ""))
    if not ok:
        FAILED.append(label)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=17481)
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    tls_port, plain_port = args.port, args.port + 1

    tmp = Path(tempfile.mkdtemp(prefix="tls-live-"))
    env = dict(os.environ, SYNTHADOC_HOME=str(tmp / "home"), PYTHONPATH=str(REPO),
               GEMINI_API_KEY="unused", ANTHROPIC_API_KEY="unused", OPENAI_API_KEY="unused")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env.pop(name, None)
    boot = [sys.executable, "-c", "from synthadoc.cli.main import app; app()"]
    servers: list[subprocess.Popen] = []

    def cli(*a, stdin=None, ok=True):
        r = subprocess.run([*boot, *a], input=stdin, text=True, env=env, capture_output=True, cwd=tmp)
        if ok and r.returncode:
            raise SystemExit(f"synthadoc {' '.join(a)} failed:\n{r.stdout}\n{r.stderr}")
        return r

    def start(wiki: Path, port: int, log: Path) -> subprocess.Popen:  # port: from the wiki's config
        handle = open(log, "w", encoding="utf-8")
        proc = subprocess.Popen([*boot, "serve", "-w", str(wiki)],
                                env=env, cwd=tmp, stdout=handle, stderr=subprocess.STDOUT)
        servers.append(proc)
        return proc

    def wait_ready(port: int, cert: Path | None) -> bool:
        context = ssl.create_default_context(cafile=str(cert)) if cert else None
        scheme = "https" if cert else "http"
        host = "localhost" if cert else "127.0.0.1"
        for _ in range(120):
            try:
                urllib.request.urlopen(f"{scheme}://{host}:{port}/health", timeout=1, context=context)
                return True
            except Exception:
                time.sleep(0.5)
        return False

    def stop_own(proc: subprocess.Popen) -> None:
        proc.terminate()
        try:
            proc.wait(15)
        except subprocess.TimeoutExpired:
            proc.kill()

    def configure(wiki: Path, extra_server: str = "") -> None:
        config = wiki / ".synthadoc" / "config.toml"
        text = config.read_text(encoding="utf-8")
        text = re.sub(r"(?m)^\s*(port|tls_cert|tls_key)\s*=.*\n", "", text)
        if "[auth]" in text:
            text = re.sub(r"(?m)^enforce\s*=.*$", "enforce = true", text)
        else:
            text += "\n[auth]\nenforce = true\n"
        if extra_server:
            text = text.replace("[server]\n", "[server]\n" + extra_server, 1) if "[server]" in text \
                else text + "\n[server]\n" + extra_server
        config.write_text(text, encoding="utf-8")

    try:
        print("setting up two wikis")
        cli("install", "history-of-computing", "--target", str(tmp / "wikis"), "--demo",
            "--port", str(tls_port))
        cli("install", "ai-research", "--target", str(tmp / "wikis"), "--demo", "--port", str(plain_port))
        tls_wiki, plain_wiki = tmp / "wikis" / "history-of-computing", tmp / "wikis" / "ai-research"
        cert, key = make_tls_pair(tmp / "tls", names=("localhost", "127.0.0.1"), days=365)
        configure(tls_wiki, f'port = {tls_port}\ntls_cert = "{cert.as_posix()}"\ntls_key = "{key.as_posix()}"\n')
        configure(plain_wiki, f"port = {plain_port}\n")
        for wiki in (tls_wiki, plain_wiki):
            for user, role in (("ann", "viewer"), ("dan", "admin")):
                cli("user", "add", "--name", user, "--role", role, "--password-stdin", "-w", str(wiki),
                    stdin=PW + "\n")

        log = tmp / "tls.log"
        start(tls_wiki, tls_port, log)
        start(plain_wiki, plain_port, tmp / "plain.log")
        up = wait_ready(tls_port, cert)
        check("HTTPS server answers /health with the certificate trusted (name localhost)", up)
        if not up:
            print(log.read_text(encoding="utf-8", errors="replace")[-2000:])
            return 1
        check("plain wiki answers over plain HTTP", wait_ready(plain_port, None))

        print("transport")
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{tls_port}/health", timeout=3)
            check("a plain-HTTP request to the TLS port fails", False, "it was answered")
        except Exception as exc:
            check("a plain-HTTP request to the TLS port fails", True, type(exc).__name__)
        try:
            old = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            old.check_hostname = False
            old.verify_mode = ssl.CERT_NONE
            with warnings.catch_warnings():              # offering TLS 1.1 is the point here
                warnings.simplefilter("ignore", DeprecationWarning)
                old.minimum_version = ssl.TLSVersion.TLSv1
                old.maximum_version = ssl.TLSVersion.TLSv1_1
            urllib.request.urlopen(f"https://127.0.0.1:{tls_port}/health", timeout=3, context=old)
            check("TLS 1.1 is refused", False, "it was answered")
        except (ssl.SSLError, ValueError, urllib.error.URLError, OSError) as exc:
            check("TLS 1.1 is refused", True, type(exc).__name__)
        context = ssl.create_default_context(cafile=str(cert))
        request = urllib.request.Request(
            f"https://localhost:{tls_port}/auth/login", method="POST",
            data=json.dumps({"username": "ann", "password": PW}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=10, context=context) as response:
            cookie = response.headers.get("Set-Cookie", "")
        check("the sign-in cookie is Secure", "secure" in cookie.lower(), cookie.split(";")[0][:20] + "...")

        print("the CLI on the same machine")
        status = cli("status", "-w", str(tls_wiki), ok=False)
        check("status reaches the TLS server", status.returncode == 0, status.stdout.strip().splitlines()[0]
              if status.stdout.strip() else status.stderr.strip()[:120])
        listing = cli("status", "--all", ok=False)
        check("status --all lists the TLS wiki as running",
              bool(re.search(r"history-of-computing.*(running|up)", listing.stdout, re.I)), "")

        print("cross-wiki, both directions")
        cli("cross-wiki", "link", "history-of-computing", "ai-research")
        cli("cross-wiki", "link", "ai-research", "history-of-computing")
        probe = (
            "import asyncio, sys\n"
            "from pathlib import Path\n"
            "from unittest.mock import MagicMock\n"
            "from synthadoc.auth import peers\n"
            "from synthadoc.cli._wiki import read_registry_all, peer_base_url\n"
            "from synthadoc.agents.cross_wiki_query_agent import CrossWikiQueryAgent\n"
            "own, other = sys.argv[1], sys.argv[2]\n"
            "reg = read_registry_all()\n"
            "headers = peers.peer_headers(Path(reg[own]['path']), reg, own, allow_plain_http=False)\n"
            "agent = CrossWikiQueryAgent(provider=MagicMock(), registry=reg, own_wiki_name=own)\n"
            "r = asyncio.run(agent._fetch_retrieve(peer_base_url(reg[other]), 'history', ['history'],\n"
            "                                      headers=headers.get(other)))\n"
            "print('OK', r.wiki_name, len(r.pages))\n")
        for own, other in (("ai-research", "history-of-computing"), ("history-of-computing", "ai-research")):
            r = subprocess.run([sys.executable, "-c", probe, own, other], env=env, cwd=tmp,
                               text=True, capture_output=True)
            check(f"{own} reads {other}", r.returncode == 0 and r.stdout.startswith("OK"),
                  (r.stdout or r.stderr).strip().splitlines()[-1][:120] if (r.stdout or r.stderr).strip() else "")

        print("the startup log")
        text = log.read_text(encoding="utf-8", errors="replace")
        check("no proxy advice with TLS on", "TLS proxy" not in text and "proxy in front" not in text)

        print("stop")
        stopped = cli("stop", "-w", str(tls_wiki), ok=False)
        check("stop reaches the TLS server", stopped.returncode == 0, stopped.stdout.strip()[:100])
        time.sleep(2)
        stop_own(servers[0])

        print("a certificate with 5 days left")
        short_cert, short_key = make_tls_pair(tmp / "tls-short", names=("localhost", "127.0.0.1"), days=5)
        configure(tls_wiki, f'port = {tls_port}\ntls_cert = "{short_cert.as_posix()}"\ntls_key = "{short_key.as_posix()}"\n')
        log2 = tmp / "tls-short.log"
        start(tls_wiki, tls_port, log2)
        wait_ready(tls_port, short_cert)
        text2 = log2.read_text(encoding="utf-8", errors="replace")
        check("startup warns the certificate expires soon", "expires in" in text2 and "restart" in text2.lower(),
              (re.search(r"expires in \d+ days", text2) or [""])[0])
    finally:
        for proc in servers:
            if proc.poll() is None:
                stop_own(proc)
        shutil.rmtree(tmp, ignore_errors=True)

    print("\nFAILED: " + ", ".join(FAILED) if FAILED else "\nall lines ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
