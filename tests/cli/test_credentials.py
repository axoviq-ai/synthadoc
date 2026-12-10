# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Which credential the CLI sends, and where."""
from __future__ import annotations

import pytest

from synthadoc.auth.admin_key import ensure_admin_key, marker_path, write_marker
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


def test_admin_key_goes_to_the_admin_url_while_its_listener_runs(env):
    made = ensure_admin_key(env)
    write_marker(marker_path(env))
    t = target_for(env, cfg_for(env))
    assert t.url == "http://127.0.0.1:17070" and t.kind == "admin"
    assert t.headers == {"Authorization": "Bearer " + made.secret.reveal().decode()}


def test_the_env_key_wins_over_the_admin_key(env, monkeypatch):
    ensure_admin_key(env)
    write_marker(marker_path(env))
    monkeypatch.setenv(ENV_NAME, KEY)
    assert target_for(env, cfg_for(env)).kind == "env"


def test_no_credential_is_an_error_with_a_fix(env):
    with pytest.raises(NoCredential) as err:
        target_for(env, cfg_for(env))
    assert ENV_NAME in err.value.hint


def test_the_admin_key_is_never_sent_beyond_loopback(env):
    ensure_admin_key(env)
    write_marker(marker_path(env))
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


def test_the_admin_key_is_withheld_when_no_listener_is_known_to_run(env):
    """No marker (server down, or not ours to trust): the key is not sent to the port."""
    ensure_admin_key(env)
    t = target_for(env, cfg_for(env))
    assert t.kind == "none" and t.headers == {} and t.url == "http://127.0.0.1:17070"


def test_the_admin_key_is_withheld_when_the_marker_names_a_dead_process(env):
    import subprocess
    import sys
    ensure_admin_key(env)
    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    marker_path(env).write_text(str(done.pid))
    assert target_for(env, cfg_for(env)).headers == {}


def test_the_env_key_does_not_need_a_marker(env, monkeypatch):
    monkeypatch.setenv(ENV_NAME, KEY)
    assert target_for(env, cfg_for(env)).kind == "env"


def test_a_target_never_shows_its_key_in_its_repr(env, monkeypatch):
    monkeypatch.setenv(ENV_NAME, KEY)
    t = target_for(env, cfg_for(env))
    assert KEY not in repr(t) and KEY not in str(t)
    assert t.headers  # the header is still there for the request
