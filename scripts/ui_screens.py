# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Live check of the web UI, and the seed of the auth-handbook screenshot script.

Serves a throwaway demo wiki with sign-in on (own SYNTHADOC_HOME and ports; nothing of yours is
touched), drives headless Chrome over CDP through the sign-in, loading, error, app, menu, dialog
and narrow-window states in both themes, saves screenshots, and prints what it measured.

    python scripts/ui_screens.py [--out DIR] [--port 17391]

Needs Chrome and `pip install websocket-client`. No real keys: the server only needs *some*
value in the provider variables to start, and nothing here calls a model.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import websocket  # websocket-client

REPO = Path(__file__).resolve().parent.parent
CHROME = os.environ.get("CHROME", r"C:\Program Files\Google\Chrome\Application\chrome.exe")
PW = "quiet lantern orbit seven"
TEMP_PW = "temporary harbour velocity one"
USERS = [("ann", "viewer", False), ("bob", "contributor", False), ("cara", "operator", False),
         ("dan", "admin", False), ("eve", "viewer", True)]


class Page:
    """A tiny Chrome DevTools Protocol client: one tab, screenshots, script, key presses."""

    def __init__(self, base: str, out: Path, port: int = 9444):
        self.base, self.out, self.n, self.events = base, out, 0, []
        self.profile = tempfile.mkdtemp(prefix="ui-screens-")
        self.proc = subprocess.Popen([CHROME, "--headless=new", f"--remote-debugging-port={port}",
                                      f"--user-data-dir={self.profile}", "--no-first-run",
                                      "--hide-scrollbars", "about:blank"])
        tab = None
        for _ in range(60):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
                tab = next(t for t in tabs if t["type"] == "page")
                break
            except Exception:
                time.sleep(0.25)
        if tab is None:
            raise SystemExit("Chrome did not start")
        self.ws = websocket.create_connection(tab["webSocketDebuggerUrl"], timeout=30)
        self.cmd("Page.enable")
        self.cmd("Runtime.enable")

    def cmd(self, method, **params):
        self.n += 1
        mine = self.n
        self.ws.send(json.dumps({"id": mine, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mine:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg.get("result", {})
            self.events.append(msg)

    def size(self, w, h):
        self.cmd("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=False)
        time.sleep(0.4)

    def scheme(self, dark: bool):
        self.cmd("Emulation.setEmulatedMedia",
                 features=[{"name": "prefers-color-scheme", "value": "dark" if dark else "light"}])
        time.sleep(0.4)

    def go(self, wait=2.0):
        self.cmd("Page.navigate", url=self.base)
        time.sleep(wait)

    def js(self, expr, wait=0.0):
        r = self.cmd("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
        time.sleep(wait)
        return r.get("result", {}).get("value")

    def shot(self, name):
        data = self.cmd("Page.captureScreenshot", format="png")["data"]
        (self.out / f"{name}.png").write_bytes(base64.b64decode(data))

    def key(self, key, code, vk):
        for kind in ("keyDown", "keyUp"):
            self.cmd("Input.dispatchKeyEvent", type=kind, key=key, code=code, windowsVirtualKeyCode=vk)
        time.sleep(0.4)

    def type_into(self, selector, text):
        self.js(f"""(() => {{ const el = document.querySelector({json.dumps(selector)});
            const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
            set.call(el, {json.dumps(text)}); el.dispatchEvent(new Event('input', {{bubbles: true}})); }})()""")

    def click(self, selector, text=None, wait=0.6):
        self.js(f"""(() => {{ const els = [...document.querySelectorAll({json.dumps(selector)})];
            const el = {json.dumps(text)} ? els.find(e => e.innerText.trim() === {json.dumps(text)}) : els[0];
            el && el.click(); }})()""", wait)

    def sign_in(self, name, password):
        self.type_into("input[autocomplete=username]", name)
        self.type_into("input[type=password]", password)
        self.js("document.querySelector('form').requestSubmit()", 2.5)

    def close(self):
        try:
            self.ws.close()
        finally:
            self.proc.terminate()
            self.proc.wait(10)
            shutil.rmtree(self.profile, ignore_errors=True)


def say(label, value):
    print(f"  {label}: {value}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(REPO / "docs" / "images" / "auth-check"))
    ap.add_argument("--port", type=int, default=17391)
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    tmp = Path(tempfile.mkdtemp(prefix="ui-screens-wiki-"))
    env = dict(os.environ, SYNTHADOC_HOME=str(tmp / "home"), PYTHONPATH=str(REPO),
               GEMINI_API_KEY="unused", ANTHROPIC_API_KEY="unused", OPENAI_API_KEY="unused")

    def cli(*a, stdin=None):
        r = subprocess.run([sys.executable, "-c", "from synthadoc.cli.main import app; app()", *a],
                           input=stdin, text=True, env=env, capture_output=True, cwd=tmp)
        if r.returncode:
            raise SystemExit(f"synthadoc {' '.join(a)} failed:\n{r.stdout}\n{r.stderr}")

    server = page = None
    try:
        cli("install", "history-of-computing", "--target", str(tmp / "wikis"), "--demo")
        wiki = tmp / "wikis" / "history-of-computing"
        config = wiki / ".synthadoc" / "config.toml"
        text = config.read_text(encoding="utf-8")
        if "[auth]" not in text:
            config.write_text(text + "\n[auth]\nenforce = true\n", encoding="utf-8")
        else:
            config.write_text(text.replace("enforce = false", "enforce = true"), encoding="utf-8")
        for name, role, temporary in USERS:
            cli("user", "add", "--name", name, "--role", role, "--password-stdin", "-w", str(wiki),
                *(["--temporary"] if temporary else []), stdin=(TEMP_PW if temporary else PW) + "\n")
        server = subprocess.Popen([sys.executable, "-c", "from synthadoc.cli.main import app; app()",
                                   "serve", "-w", str(wiki), "--port", str(args.port)],
                                  env=env, cwd=tmp, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        base = f"http://127.0.0.1:{args.port}/app/"
        for _ in range(80):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{args.port}/health", timeout=1)
                break
            except Exception:
                time.sleep(0.5)
        else:
            raise SystemExit("server did not start")

        page = Page(base, out)
        p = page
        p.size(1366, 800)
        p.scheme(True)

        print("loading state (auth/me held back)")
        p.cmd("Fetch.enable", patterns=[{"urlPattern": "*auth/me*", "requestStage": "Request"}])
        p.go(wait=1.5)
        p.js("0")
        p.shot("01-loading-dark")
        say("page text", repr(p.js("document.body.innerText")))
        for e in [e for e in p.events if e.get("method") == "Fetch.requestPaused"]:
            p.cmd("Fetch.continueRequest", requestId=e["params"]["requestId"])
        p.cmd("Fetch.disable")
        time.sleep(1)

        print("sign-in screens")
        for dark in (True, False):
            p.scheme(dark)
            for w, h, tag in ((1366, 800, "desk"), (390, 760, "narrow")):
                p.size(w, h)
                p.shot(f"02-signin-{'dark' if dark else 'light'}-{tag}")
        p.size(1366, 800)
        p.scheme(True)
        say("footer", repr(p.js("document.querySelector('.about-line')?.innerText")))
        p.type_into("input[autocomplete=username]", "ann")
        p.type_into("input[type=password]", "wrong password here")
        p.js("document.querySelector('form').requestSubmit()", 1.5)
        p.shot("03-signin-error-dark")

        print("error states (answers faked)")
        for code, headers, name in ((429, [{"name": "Retry-After", "value": "12"}], "04-limited-dark"),
                                    (503, [], "05-unreachable-dark")):
            p.events.clear()
            p.cmd("Fetch.enable", patterns=[{"urlPattern": "*auth/me*", "requestStage": "Request"}])
            p.go(wait=1.0)
            p.js("0")                                  # reads what Chrome has sent meanwhile
            for e in [e for e in p.events if e.get("method") == "Fetch.requestPaused"]:
                p.cmd("Fetch.fulfillRequest", requestId=e["params"]["requestId"], responseCode=code,
                      responseHeaders=headers, body=base64.b64encode(b"{}").decode())
            p.events.clear()
            time.sleep(1.2)
            p.shot(name)
            say(f"{code} text", repr(p.js("document.querySelector('.auth-card')?.innerText")))
            say(f"{code} focus", p.js("document.activeElement.innerText"))
            p.cmd("Fetch.disable")

        print("forced password screen (eve)")
        p.go()
        p.sign_in("eve", TEMP_PW)
        p.shot("06-forced-password-dark")
        say("who", repr(p.js("document.querySelector('.auth-card p strong')?.innerText")))
        say("focus", p.js("document.activeElement.getAttribute('autocomplete') + ' / ' + document.activeElement.type"))
        p.click(".auth-card button", "Sign out", 1.5)

        print("the app, signed in as ann (viewer)")
        p.sign_in("ann", PW)
        p.shot("07-app-viewer-dark")
        say("account bar", repr(p.js("document.querySelector('.account-bar')?.innerText")))
        say("focus after sign-in", p.js("document.activeElement.className"))
        say("sidebar footer", repr(p.js("document.querySelector('.sidebar .about-line')?.innerText")))
        say("bar rect", p.js("JSON.stringify(document.querySelector('.account-bar')?.getBoundingClientRect())"))
        say("hero-bg dark", p.js("!!document.querySelector('.hero-bg')"))
        p.scheme(False)
        say("hero-bg after the OS switched to light (no reload)", p.js("!!document.querySelector('.hero-bg')"))
        p.shot("08-app-viewer-light")
        p.scheme(True)

        print("account menu")
        p.click(".account-button")
        p.shot("09-menu-dark")
        say("focus", repr(p.js("document.activeElement.innerText")))
        p.key("Escape", "Escape", 27)
        say("focus after Escape", p.js("document.activeElement.className"))

        print("password dialog")
        p.click(".account-button")
        p.click(".account-list [role=menuitem]", "Change password", 0.8)
        p.shot("10-password-dialog-dark")
        say("dialog", p.js("document.querySelector('[role=dialog]')?.getAttribute('aria-modal')"))
        say("app inert", p.js("document.querySelector('.auth-app')?.inert"))
        say("focus", p.js("document.activeElement.type + ' ' + document.activeElement.autocomplete"))
        say("tabbable behind", p.js("[...document.querySelectorAll('.auth-app button, .auth-app textarea, .auth-app a')]"
                                    ".filter(e => !e.closest('[inert]')).length"))
        p.scheme(False)
        p.shot("10-password-dialog-light")
        p.scheme(True)
        p.key("Escape", "Escape", 27)
        say("focus after Escape", p.js("document.activeElement.className"))

        print("narrow window (390 px)")
        p.size(390, 760)
        p.shot("11-narrow-closed-dark")
        say("scrollWidth", p.js("document.documentElement.scrollWidth"))
        say("main width", p.js("document.querySelector('.main-panel').getBoundingClientRect().width"))
        say("sidebar visibility", p.js("getComputedStyle(document.querySelector('.sidebar')).visibility"))
        p.click(".drawer-btn", None, 0.6)
        p.shot("12-narrow-drawer-dark")
        say("sidebar visibility open", p.js("getComputedStyle(document.querySelector('.sidebar')).visibility"))
        say("focus", repr(p.js("document.activeElement.innerText")))
        p.key("Escape", "Escape", 27)
        say("focus after Escape", p.js("document.activeElement.className"))
        p.scheme(False)
        p.shot("13-narrow-closed-light")
        p.size(768, 760)
        say("768 px main width", p.js("document.querySelector('.main-panel').getBoundingClientRect().width"))
        p.size(1366, 800)
        p.scheme(True)

        print("sign out")
        p.click(".account-button")
        p.click(".account-list [role=menuitem]", "Sign out", 1.5)
        say("focus", p.js("document.activeElement.getAttribute('autocomplete')"))
        print(f"screenshots in {out}")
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
