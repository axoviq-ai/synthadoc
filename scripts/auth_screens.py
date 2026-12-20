# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Screenshots for the authentication handbook (docs/images/auth/).

Installs the bundled demo wiki into a temporary folder with sign-in on (own SYNTHADOC_HOME and
port; nothing of yours is touched, and your running servers are left alone), makes one user per
role and one staged page, drives headless Chrome through each role's first screens, and saves
the images. Run it again after a UI change to retake them.

Nothing that identifies the machine may reach an image: before every screenshot the page text is
searched for the real OS user name, the home and temporary folders and the host name, and the
script stops if any appears. The users shown are the demo ones (ann, bob, cara, dan, eve).

    python scripts/auth_screens.py [--out DIR] [--port 17491]

Needs Chrome and `pip install websocket-client`. No real keys; nothing here calls a model.
"""
from __future__ import annotations

import argparse
import getpass
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ui_screens import PW, TEMP_PW, Page, say  # noqa: E402

USERS = [("ann", "viewer", False), ("bob", "contributor", False), ("cara", "operator", False),
         ("dan", "admin", False), ("eve", "viewer", True)]
WINDOW = (1280, 760)


def forbidden_strings(*extra: Path) -> list[str]:
    """What must never be visible: the OS user, the host, and the folders this run uses."""
    names = {getpass.getuser(), socket.gethostname(), str(Path.home()), tempfile.gettempdir(),
             os.environ.get("USERPROFILE", ""), os.environ.get("USERNAME", ""), *map(str, extra)}
    names |= {n.replace("\\", "/") for n in names}
    return sorted(n for n in names if len(n) >= 3)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(REPO / "docs" / "images" / "auth"))
    ap.add_argument("--port", type=int, default=17491)
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    tmp = Path(tempfile.mkdtemp(prefix="auth-screens-"))
    env = dict(os.environ, SYNTHADOC_HOME=str(tmp / "home"), PYTHONPATH=str(REPO),
               GEMINI_API_KEY="unused", ANTHROPIC_API_KEY="unused", OPENAI_API_KEY="unused")
    boot = [sys.executable, "-c", "from synthadoc.cli.main import app; app()"]
    hidden = forbidden_strings(tmp)

    def cli(*a, stdin=None):
        r = subprocess.run([*boot, *a], input=stdin, text=True, env=env, capture_output=True, cwd=tmp)
        if r.returncode:
            raise SystemExit(f"synthadoc {' '.join(a)} failed:\n{r.stdout}\n{r.stderr}")

    server = page = None
    try:
        cli("install", "history-of-computing", "--target", str(tmp / "wikis"), "--demo",
            "--port", str(args.port))
        wiki = tmp / "wikis" / "history-of-computing"
        config = wiki / ".synthadoc" / "config.toml"
        text = config.read_text(encoding="utf-8")
        config.write_text(text + "\n[auth]\nenforce = true\n" if "[auth]" not in text
                          else text.replace("enforce = false", "enforce = true"), encoding="utf-8")
        for name, role, temporary in USERS:
            cli("user", "add", "--name", name, "--role", role, "--password-stdin", "-w", str(wiki),
                *(["--temporary"] if temporary else []), stdin=(TEMP_PW if temporary else PW) + "\n")

        sys.path.insert(0, str(REPO))
        from synthadoc.storage.wiki import WikiPage, WikiStorage
        staged = wiki / "wiki" / "candidates"
        staged.mkdir(exist_ok=True)
        WikiStorage(staged).write_page("ada-lovelace-notes", WikiPage(
            title="Ada Lovelace and the Analytical Engine", tags=["people"], status="active",
            confidence="medium", sources=[], created="2026-12-01",
            content="# Ada Lovelace and the Analytical Engine\n\nIn 1843 Ada Lovelace published notes "
                    "that described how the Analytical Engine could be programmed, including a "
                    "method for computing Bernoulli numbers.\n"))

        server = subprocess.Popen([*boot, "serve", "-w", str(wiki)], env=env, cwd=tmp,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(120):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{args.port}/health", timeout=1)
                break
            except Exception:
                time.sleep(0.5)
        else:
            raise SystemExit("server did not start")

        page = Page(f"http://127.0.0.1:{args.port}/app/", out, port=9455)
        p = page
        shots: list[str] = []

        def shot(name: str) -> None:
            seen = p.js("document.body.innerText + ' ' + document.title + ' ' + "
                        "[...document.querySelectorAll('input')].map(i => i.value).join(' ')") or ""
            leaks = [h for h in hidden if h.lower() in seen.lower()]
            if leaks:
                raise SystemExit(f"{name}: the page shows {leaks}; nothing was saved for it")
            p.shot(name)
            shots.append(name)
            if os.environ.get("AUTH_SCREENS_DUMP"):          # what a role is offered, for the handbook
                say("controls", p.js("JSON.stringify([...document.querySelectorAll('button, [role=button], textarea, a.chip, .hint-chip')]"
                                     ".filter(e => e.offsetParent).map(e => (e.innerText || e.placeholder || e.ariaLabel || '').trim().slice(0, 40))"
                                     ".filter(Boolean))"))
            say("saved", name)

        def sign_out() -> None:
            p.click(".account-button")
            p.click(".account-list [role=menuitem]", "Sign out", 1.5)
            if p.js("!!document.querySelector('.account-bar')"):
                raise SystemExit("sign-out did not return to the sign-in screen")

        def signed_in_as(name: str) -> None:
            bar = p.js("document.querySelector('.account-bar')?.innerText") or ""
            if name not in bar:
                raise SystemExit(f"expected to be signed in as {name}; the account bar says {bar!r}")

        p.size(*WINDOW)
        p.scheme(False)
        p.go()
        shot("01-sign-in")

        p.sign_in("eve", TEMP_PW)
        if "Choose a new password" not in (p.js("document.body.innerText") or ""):
            raise SystemExit("eve was not asked for a new password")
        shot("02-temporary-password")
        p.click(".auth-card button", "Sign out", 1.5)          # this screen has no account bar yet

        p.sign_in("ann", PW)
        signed_in_as("ann")
        shot("03-viewer")
        p.click(".account-button")
        shot("04-account-menu")
        p.key("Escape", "Escape", 27)
        sign_out()

        p.sign_in("bob", PW)
        signed_in_as("bob")
        p.click(".tab-btn", "Review (1)", 1.5)
        p.click(".review-item", None, 1.2)
        if "Ada Lovelace" not in (p.js("document.body.innerText") or ""):
            raise SystemExit("the staged page is not shown in Review")
        shot("05-contributor-review")
        sign_out()

        p.sign_in("cara", PW)
        signed_in_as("cara")
        p.click(".tab-btn", "Review (1)", 1.5)
        p.click(".review-item", None, 1.2)
        if p.js("![...document.querySelectorAll('button')].some(b => b.innerText.trim() === 'Promote')"):
            raise SystemExit("an operator should see Promote")
        shot("06-operator-review")
        sign_out()

        p.sign_in("dan", PW)
        signed_in_as("dan")
        shot("07-admin")
        say("images", f"{len(shots)} in {out}")
        return 0
    finally:
        if page:
            page.close()
        if server:
            server.terminate()
            try:
                server.wait(10)
            except subprocess.TimeoutExpired:
                server.kill()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
