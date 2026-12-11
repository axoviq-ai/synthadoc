# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Which credential the CLI sends, and where."""
from __future__ import annotations

import pytest

from synthadoc.auth.admin_key import ensure_admin_key
from synthadoc.cli import _credentials
from synthadoc.cli._credentials import ENV_NAME, NoCredential, target_for
from synthadoc.config import load_config

KEY = "sd_" + "a" * 12 + "_" + "b" * 64
BASE = '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'


@pytest.fixture
def env(tmp_wiki, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    for name in (ENV_NAME, ENV_NAME + "_FILE", "SYNTHADOC_SECRET_AUTH_ADMIN_KEY",
                 "SYNTHADOC_SECRET_AUTH_ADMIN_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    return tmp_wiki


def cfg_for(root, extra="[auth]\nenforce = true\n"):
    path = root / ".synthadoc" / "config.toml"
    path.write_text(BASE + extra)
    return load_config(project_config=path)


def test_enforcement_off_sends_nothing(env, monkeypatch):
    monkeypatch.setenv(ENV_NAME, KEY)
    t = target_for(env, cfg_for(env, ""))
    assert (t.url, t.headers, t.kind) == ("http://127.0.0.1:7070", {}, "none")


def test_env_key_goes_to_the_public_url(env, monkeypatch):
    monkeypatch.setenv(ENV_NAME, KEY)
    t = target_for(env, cfg_for(env))
    assert t.url == "http://127.0.0.1:7070" and t.kind == "env"
    assert t.headers == {"Authorization": f"Bearer {KEY}"}


def test_admin_key_goes_to_the_admin_url_once_the_server_proves_it_holds_the_key(env, monkeypatch):
    made = ensure_admin_key(env)
    monkeypatch.setattr(_credentials, "server_proves_key", lambda url, key: True)
    t = target_for(env, cfg_for(env))
    assert t.url == "http://127.0.0.1:17070" and t.kind == "admin"
    assert t.headers == {"Authorization": "Bearer " + made.secret.reveal().decode()}


def test_the_env_key_wins_over_the_admin_key(env, monkeypatch):
    ensure_admin_key(env)
    monkeypatch.setattr(_credentials, "server_proves_key", lambda url, key: True)
    monkeypatch.setenv(ENV_NAME, KEY)
    assert target_for(env, cfg_for(env)).kind == "env"


def test_no_credential_is_an_error_with_a_fix(env):
    with pytest.raises(NoCredential) as err:
        target_for(env, cfg_for(env))
    assert ENV_NAME in err.value.hint


def test_the_admin_key_is_never_sent_beyond_loopback(env):
    ensure_admin_key(env)
    with pytest.raises(NoCredential) as err:
        target_for(env, cfg_for(env, '[auth]\nenforce = true\n[server]\nadmin_host = "0.0.0.0"\n'))
    assert "loopback" in err.value.message


@pytest.mark.parametrize("value", [KEY + "\r\n", chr(0xFEFF) + KEY, "  " + KEY + "  "])
def test_a_valid_key_is_trimmed(env, monkeypatch, value):
    monkeypatch.setenv(ENV_NAME, value)
    assert target_for(env, cfg_for(env)).headers == {"Authorization": f"Bearer {KEY}"}


def test_a_malformed_key_is_a_local_error_that_does_not_echo_it(env, monkeypatch):
    bad = "totally-not-a-key-CANARY"
    monkeypatch.setenv(ENV_NAME, bad)
    with pytest.raises(NoCredential) as err:
        target_for(env, cfg_for(env))
    assert bad not in err.value.message and bad not in err.value.hint


def test_the_key_can_come_from_a_file(env, monkeypatch, tmp_path):
    f = tmp_path / "key.txt"
    f.write_text(KEY + "\n")
    monkeypatch.setenv(ENV_NAME + "_FILE", str(f))
    assert target_for(env, cfg_for(env)).headers["Authorization"] == f"Bearer {KEY}"


def test_an_unreadable_key_file_is_a_local_error(env, monkeypatch, tmp_path):
    monkeypatch.setenv(ENV_NAME + "_FILE", str(tmp_path / "missing.txt"))
    with pytest.raises(NoCredential):
        target_for(env, cfg_for(env))


def test_the_admin_key_is_withheld_when_the_server_does_not_prove_it_holds_the_key(env, monkeypatch):
    """A stopped server's free port, a squatter, an older server: nothing is sent."""
    ensure_admin_key(env)
    seen = []
    monkeypatch.setattr(_credentials, "server_proves_key", lambda url, key: seen.append(url) or False)
    t = target_for(env, cfg_for(env))
    assert t.kind == "none" and t.headers == {} and t.url == "http://127.0.0.1:17070"
    assert seen == ["http://127.0.0.1:17070"]


def test_the_env_key_needs_no_proof_from_the_server(env, monkeypatch):
    monkeypatch.setenv(ENV_NAME, KEY)
    monkeypatch.setattr(_credentials, "server_proves_key", lambda url, key: 1 / 0)
    assert target_for(env, cfg_for(env)).kind == "env"


def test_a_target_never_shows_its_key_in_its_repr(env, monkeypatch):
    monkeypatch.setenv(ENV_NAME, KEY)
    t = target_for(env, cfg_for(env))
    assert KEY not in repr(t) and KEY not in str(t)
    assert t.headers  # the header is still there for the request


# ----------------------------------------------- server_proves_key against canned replies

class Reply:
    def __init__(self, status=200, body=None, boom=None):
        self.status_code, self._body, self._boom = status, body, boom

    def json(self):
        if self._boom:
            raise ValueError("not json")
        return self._body


def _answer(monkeypatch, make_reply):
    seen = []

    def fake(url, params, timeout):
        seen.append(params["challenge"])
        reply = make_reply(params["challenge"])
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(_credentials, "_http_get", fake)
    return seen


def test_the_right_proof_is_accepted_and_each_check_uses_a_fresh_challenge(monkeypatch):
    from synthadoc.auth.admin_key import generate_admin_key, proof
    key = generate_admin_key()
    seen = _answer(monkeypatch, lambda c: Reply(200, {"status": "ok", "proof": proof(key, c)}))
    assert _credentials.server_proves_key("http://127.0.0.1:17070", key) is True
    assert _credentials.server_proves_key("http://127.0.0.1:17070", key) is True
    assert len(seen) == 2 and seen[0] != seen[1] and all(len(c) == 64 for c in seen)


@pytest.mark.parametrize("make_reply", [
    lambda c: Reply(200, {"status": "ok"}),                              # an older server: no proof
    lambda c: Reply(200, {"status": "ok", "proof": "0" * 64}),           # a wrong proof
    lambda c: Reply(200, {"status": "ok", "proof": 12345}),
    lambda c: Reply(200, ["not", "a", "dict"]),
    lambda c: Reply(200, boom=True),                                     # not JSON at all
    lambda c: Reply(401, {"detail": "no"}),
    lambda c: Reply(404, {}),
    lambda c: ConnectionError("nothing is listening"),
    lambda c: TimeoutError("too slow"),
])
def test_anything_but_the_right_proof_withholds_the_key(monkeypatch, make_reply):
    from synthadoc.auth.admin_key import generate_admin_key
    _answer(monkeypatch, make_reply)
    assert _credentials.server_proves_key("http://127.0.0.1:17070", generate_admin_key()) is False


def test_a_proof_for_another_challenge_is_not_accepted_replay(monkeypatch):
    from synthadoc.auth.admin_key import generate_admin_key, proof
    key = generate_admin_key()
    recorded = proof(key, "ab" * 32)                                     # an earlier exchange
    _answer(monkeypatch, lambda c: Reply(200, {"proof": recorded}))
    assert _credentials.server_proves_key("http://127.0.0.1:17070", key) is False


@pytest.mark.parametrize("wrap", [lambda k: k + "\n", lambda k: "  " + k + "  ",
                                  lambda k: chr(0xFEFF) + k], ids=["newline", "spaces", "bom"])
def test_a_supplied_admin_key_is_cleaned_the_way_the_server_cleans_it(env, monkeypatch, wrap):
    from synthadoc.auth.admin_key import generate_admin_key
    key = generate_admin_key()
    ensure_admin_key(env)                                     # makes the wiki id
    monkeypatch.setenv("SYNTHADOC_SECRET_AUTH_ADMIN_KEY", wrap(key))
    proved = []
    monkeypatch.setattr(_credentials, "server_proves_key", lambda url, k: proved.append(k) or True)
    t = target_for(env, cfg_for(env))
    assert proved == [key] and t.headers == {"Authorization": "Bearer " + key}


def test_an_ipv6_admin_host_is_bracketed_in_the_url(env, monkeypatch):
    import httpx
    ensure_admin_key(env)
    monkeypatch.setattr(_credentials, "server_proves_key", lambda url, key: True)
    t = target_for(env, cfg_for(env, '[auth]\nenforce = true\n[server]\nadmin_host = "::1"\n'))
    assert t.url == "http://[::1]:17070" and httpx.URL(t.url).host == "::1"
