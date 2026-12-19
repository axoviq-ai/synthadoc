# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
import httpx
import pytest
from unittest.mock import MagicMock, patch, call

import typer

import synthadoc.cli._http as _http_module


# ── shared helpers ────────────────────────────────────────────────────────────

def _make_status_error(status: int, method: str, url: str) -> httpx.HTTPStatusError:
    req = httpx.Request(method, url)
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status
    resp.json.return_value = {"detail": f"HTTP {status}"}
    resp.text = f"HTTP {status}"
    return httpx.HTTPStatusError(str(status), request=req, response=resp)


def _fake_server_info(
    *,
    client_timeout: int = 60,
    client_llm_timeout: int = 180,
    client_stream_timeout: int = 120,
    port: int = 7070,
) -> tuple[str, MagicMock]:
    """Return a (url, cfg_mock) pair suitable for patching _server_info."""
    cfg = MagicMock()
    cfg.server.client_timeout_seconds = client_timeout
    cfg.server.client_llm_timeout_seconds = client_llm_timeout
    cfg.server.client_stream_timeout_seconds = client_stream_timeout
    cfg.server.port = port
    return (f"http://127.0.0.1:{port}", cfg)


# ── _detail() ────────────────────────────────────────────────────────────────

def test_detail_extracts_json_detail():
    from synthadoc.cli._http import _detail
    resp = MagicMock(spec=httpx.Response)
    resp.json.return_value = {"detail": "Page not found"}
    assert _detail(resp) == "Page not found"


def test_detail_falls_back_to_text():
    from synthadoc.cli._http import _detail
    resp = MagicMock(spec=httpx.Response)
    resp.json.side_effect = ValueError("not JSON")
    resp.text = "  internal server error  "
    assert _detail(resp) == "internal server error"


# ── _timeout_error() ─────────────────────────────────────────────────────────

def test_timeout_error_query_path_exits():
    from synthadoc.cli._http import _timeout_error
    with pytest.raises(typer.Exit):
        _timeout_error("/query", 60)


def test_timeout_error_jobs_path_exits():
    from synthadoc.cli._http import _timeout_error
    with pytest.raises(typer.Exit):
        _timeout_error("/jobs/123", 10)


def test_timeout_error_other_path_exits():
    from synthadoc.cli._http import _timeout_error
    with pytest.raises(typer.Exit):
        _timeout_error("/status", 30)


# ── get() ────────────────────────────────────────────────────────────────────

def test_get_connect_error_exits():
    with patch.object(_http_module, "_server_info", return_value=_fake_server_info()), \
         patch.object(httpx, "get", side_effect=httpx.ConnectError("refused")):
        with pytest.raises(typer.Exit):
            _http_module.get("my-wiki", "/status")


def test_get_read_timeout_exits():
    with patch.object(_http_module, "_server_info", return_value=_fake_server_info()), \
         patch.object(httpx, "get", side_effect=httpx.ReadTimeout("timeout")):
        with pytest.raises(typer.Exit):
            _http_module.get("my-wiki", "/query")


def test_get_http_status_error_exits():
    err = _make_status_error(500, "GET", "http://127.0.0.1:7070/status")
    with patch.object(_http_module, "_server_info", return_value=_fake_server_info()), \
         patch.object(httpx, "get", side_effect=err):
        with pytest.raises(typer.Exit):
            _http_module.get("my-wiki", "/status")


# ── post() ───────────────────────────────────────────────────────────────────

def test_post_connect_error_exits():
    with patch.object(_http_module, "_server_info", return_value=_fake_server_info()), \
         patch.object(httpx, "post", side_effect=httpx.ConnectError("refused")):
        with pytest.raises(typer.Exit):
            _http_module.post("my-wiki", "/ingest", {})


def test_post_read_timeout_exits():
    with patch.object(_http_module, "_server_info", return_value=_fake_server_info()), \
         patch.object(httpx, "post", side_effect=httpx.ReadTimeout("timeout")):
        with pytest.raises(typer.Exit):
            _http_module.post("my-wiki", "/jobs/cancel", {})


def test_post_http_status_error_exits():
    err = _make_status_error(422, "POST", "http://127.0.0.1:7070/ingest")
    with patch.object(_http_module, "_server_info", return_value=_fake_server_info()), \
         patch.object(httpx, "post", side_effect=err):
        with pytest.raises(typer.Exit):
            _http_module.post("my-wiki", "/ingest", {"source": "x"})


def test_post_default_timeout_uses_client_timeout():
    """post() with no flags uses client_timeout_seconds from config."""
    mock_resp = MagicMock(spec=httpx.Response)
    mock_resp.json.return_value = {"ok": True}
    with patch.object(_http_module, "_server_info",
                      return_value=_fake_server_info(client_timeout=55)), \
         patch.object(httpx, "post", return_value=mock_resp) as mock_post:
        _http_module.post("my-wiki", "/jobs/ingest", {"source": "x"})
    _, kwargs = mock_post.call_args
    assert kwargs["timeout"] == 55


def test_post_llm_flag_uses_llm_timeout():
    """post(..., llm=True) uses client_llm_timeout_seconds from config."""
    mock_resp = MagicMock(spec=httpx.Response)
    mock_resp.json.return_value = {"ok": True}
    with patch.object(_http_module, "_server_info",
                      return_value=_fake_server_info(client_llm_timeout=200)), \
         patch.object(httpx, "post", return_value=mock_resp) as mock_post:
        _http_module.post("my-wiki", "/analyse", {"source": "x"}, llm=True)
    _, kwargs = mock_post.call_args
    assert kwargs["timeout"] == 200


def test_post_explicit_timeout_wins_over_config():
    """An explicit timeout= always takes precedence over both config values."""
    mock_resp = MagicMock(spec=httpx.Response)
    mock_resp.json.return_value = {"ok": True}
    with patch.object(_http_module, "_server_info",
                      return_value=_fake_server_info(client_timeout=60, client_llm_timeout=180)), \
         patch.object(httpx, "post", return_value=mock_resp) as mock_post:
        _http_module.post("my-wiki", "/analyse", {"source": "x"}, timeout=42, llm=True)
    _, kwargs = mock_post.call_args
    assert kwargs["timeout"] == 42


# ── delete() ─────────────────────────────────────────────────────────────────

def test_delete_connect_error_exits():
    with patch.object(_http_module, "_server_info", return_value=_fake_server_info()), \
         patch.object(httpx, "delete", side_effect=httpx.ConnectError("refused")):
        with pytest.raises(typer.Exit):
            _http_module.delete("my-wiki", "/jobs/abc")


def test_delete_passes_the_targets_verify_value():
    """The public URL of a TLS server is reached with verify off (literal 127.0.0.1 only)."""
    from synthadoc.cli._credentials import Target
    seen = {}

    def fake_delete(url, **kwargs):
        seen.update(kwargs)
        return MagicMock(json=lambda: {"ok": True}, raise_for_status=lambda: None)

    target = Target("https://127.0.0.1:7070", {}, "none", False)
    with patch.object(_http_module, "_call_target", return_value=(target, _fake_server_info()[1])), \
         patch.object(httpx, "delete", side_effect=fake_delete):
        _http_module.delete("my-wiki", "/jobs/abc")
    assert seen["verify"] is False


def test_delete_http_status_error_exits():
    err = _make_status_error(404, "DELETE", "http://127.0.0.1:7070/jobs/abc")
    with patch.object(_http_module, "_server_info", return_value=_fake_server_info()), \
         patch.object(httpx, "delete", side_effect=err):
        with pytest.raises(typer.Exit):
            _http_module.delete("my-wiki", "/jobs/abc")


# ── get_stream() ─────────────────────────────────────────────────────────────

def test_get_stream_yields_events():
    """get_stream must yield (event_name, data) tuples for SSE lines."""
    sse_body = "event: token\ndata: {\"text\": \"hello\"}\n\nevent: done\ndata: {}\n\n"

    mock_resp = MagicMock()
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)
    mock_resp.raise_for_status = MagicMock()
    mock_resp.iter_lines = MagicMock(return_value=iter(sse_body.splitlines()))

    mock_client = MagicMock()
    mock_client.__enter__ = lambda s: s
    mock_client.__exit__ = MagicMock(return_value=False)
    mock_client.stream = MagicMock(return_value=mock_resp)

    with patch.object(_http_module, "_server_info", return_value=_fake_server_info()), \
         patch.object(_http_module.httpx, "Client", return_value=mock_client):
        events = list(_http_module.get_stream("my-wiki", "/query/stream", q="test"))

    assert events[0] == ("token", {"text": "hello"})
    assert events[1] == ("done", {})


def test_get_stream_default_timeout_uses_stream_timeout():
    """get_stream() with no explicit timeout uses client_stream_timeout_seconds."""
    mock_resp = MagicMock()
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)
    mock_resp.raise_for_status = MagicMock()
    mock_resp.iter_lines = MagicMock(return_value=iter([]))

    mock_client = MagicMock()
    mock_client.__enter__ = lambda s: s
    mock_client.__exit__ = MagicMock(return_value=False)
    mock_client.stream = MagicMock(return_value=mock_resp)

    captured = {}

    def fake_client(timeout, trust_env, verify=True):
        captured.update(timeout=timeout, trust_env=trust_env)
        return mock_client

    with patch.object(_http_module, "_server_info",
                      return_value=_fake_server_info(client_stream_timeout=99)), \
         patch.object(_http_module.httpx, "Client", side_effect=fake_client):
        list(_http_module.get_stream("my-wiki", "/query/stream"))

    assert captured == {"timeout": 99, "trust_env": False}


def test_get_stream_connect_error_exits():
    """get_stream ConnectError must call _no_server."""
    mock_client = MagicMock()
    mock_client.__enter__ = lambda s: s
    mock_client.__exit__ = MagicMock(return_value=False)
    mock_client.stream = MagicMock(side_effect=httpx.ConnectError("refused"))

    with patch.object(_http_module, "_server_info", return_value=_fake_server_info()), \
         patch.object(_http_module.httpx, "Client", return_value=mock_client):
        with pytest.raises(typer.Exit):
            list(_http_module.get_stream("my-wiki", "/query/stream", q="test"))


def test_get_stream_read_timeout_exits():
    """get_stream ReadTimeout must call _timeout_error."""
    mock_client = MagicMock()
    mock_client.__enter__ = lambda s: s
    mock_client.__exit__ = MagicMock(return_value=False)
    mock_client.stream = MagicMock(side_effect=httpx.ReadTimeout("timeout"))

    with patch.object(_http_module, "_server_info", return_value=_fake_server_info()), \
         patch.object(_http_module.httpx, "Client", return_value=mock_client):
        with pytest.raises(typer.Exit):
            list(_http_module.get_stream("my-wiki", "/query/stream", q="test"))


def test_get_stream_http_status_error_exits():
    """get_stream HTTPStatusError must call cli_error."""
    mock_resp_inner = MagicMock()
    mock_resp_inner.__enter__ = lambda s: s
    mock_resp_inner.__exit__ = MagicMock(return_value=False)
    err = _make_status_error(500, "GET", "http://127.0.0.1:7070/query/stream")
    mock_resp_inner.raise_for_status = MagicMock(side_effect=err)

    mock_client = MagicMock()
    mock_client.__enter__ = lambda s: s
    mock_client.__exit__ = MagicMock(return_value=False)
    mock_client.stream = MagicMock(return_value=mock_resp_inner)

    with patch.object(_http_module, "_server_info", return_value=_fake_server_info()), \
         patch.object(_http_module.httpx, "Client", return_value=mock_client):
        with pytest.raises(typer.Exit):
            list(_http_module.get_stream("my-wiki", "/query/stream", q="test"))


def test_get_stream_malformed_json_yields_raw():
    """get_stream must yield raw string dict when data line is not valid JSON."""
    sse_body = "event: token\ndata: not-json\n\n"

    mock_resp = MagicMock()
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)
    mock_resp.raise_for_status = MagicMock()
    mock_resp.iter_lines = MagicMock(return_value=iter(sse_body.splitlines()))

    mock_client = MagicMock()
    mock_client.__enter__ = lambda s: s
    mock_client.__exit__ = MagicMock(return_value=False)
    mock_client.stream = MagicMock(return_value=mock_resp)

    with patch.object(_http_module, "_server_info", return_value=_fake_server_info()), \
         patch.object(_http_module.httpx, "Client", return_value=mock_client):
        events = list(_http_module.get_stream("my-wiki", "/query/stream", q="test"))

    assert events[0] == ("token", {"raw": "not-json"})


# ── config parsing ────────────────────────────────────────────────────────────

def test_server_config_client_timeouts_parsed(tmp_path):
    """[server] client_*_timeout_seconds are parsed from config.toml."""
    from synthadoc.config import load_config
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "gemini", model = "gemini-2.5-flash-lite" }\n'
        "[server]\n"
        "client_timeout_seconds = 90\n"
        "client_llm_timeout_seconds = 300\n"
        "client_stream_timeout_seconds = 200\n"
    )
    cfg = load_config(project_config=cfg_file)
    assert cfg.server.client_timeout_seconds == 90
    assert cfg.server.client_llm_timeout_seconds == 300
    assert cfg.server.client_stream_timeout_seconds == 200


def test_server_config_client_timeouts_default(tmp_path):
    """Omitting client_*_timeout_seconds from config.toml gives the correct defaults."""
    from synthadoc.config import load_config
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "gemini", model = "gemini-2.5-flash-lite" }\n'
    )
    cfg = load_config(project_config=cfg_file)
    assert cfg.server.client_timeout_seconds == 60
    assert cfg.server.client_llm_timeout_seconds == 180
    assert cfg.server.client_stream_timeout_seconds == 120

# ── _server_info ConfigError path ─────────────────────────────────────────────

def test_server_info_config_error_exits(tmp_path, monkeypatch):
    """_server_info exits when load_config raises ConfigError (lines 33-34)."""
    import synthadoc.cli._wiki as wiki_mod
    import synthadoc.cli._http as http_mod
    from synthadoc import errors as E

    # Create a real wiki path with a config file so config_path.exists() is True
    (tmp_path / ".synthadoc").mkdir()
    (tmp_path / ".synthadoc" / "config.toml").write_text(
        '[agents]\ndefault = { provider = "gemini", model = "gemini-2.5-flash-lite" }\n'
    )
    # Patch _wiki._read_registry so resolve_wiki_path("mywiki") returns tmp_path
    monkeypatch.setattr(wiki_mod, "_read_registry",
                        lambda: {"mywiki": {"path": str(tmp_path)}})

    def _bad_load(*args, **kwargs):
        raise E.ConfigError(E.CFG_INVALID_TOML, "bad config value", hint="check the docs")

    monkeypatch.setattr(http_mod, "load_config", _bad_load)

    with pytest.raises((SystemExit, typer.Exit)):
        http_mod._server_info("mywiki")


# ── credentials (v1.6.0 step 6) ───────────────────────────────────────────────

from synthadoc.cli._credentials import NoCredential, Target

KEY = "sd_" + "a" * 12 + "_" + "b" * 64


def _target(kind="env", url="http://127.0.0.1:7070"):
    cfg = _fake_server_info()[1]
    headers = {} if kind == "none" else {"Authorization": f"Bearer {KEY}"}
    return Target(url, headers, kind), cfg


def _ok(payload=None):
    resp = MagicMock(spec=httpx.Response)
    resp.json.return_value = payload or {}
    resp.raise_for_status = MagicMock()
    return resp


@pytest.mark.parametrize("kind,sent", [("env", True), ("admin", True), ("none", False)])
def test_every_verb_sends_the_credential_only_when_there_is_one(kind, sent):
    seen = {}

    def grab(verb):
        def inner(url, **kw):
            seen[verb] = kw.get("headers")
            return _ok()
        return inner

    with patch.object(_http_module, "_call_target", return_value=_target(kind)), \
         patch.object(httpx, "get", side_effect=grab("get")), \
         patch.object(httpx, "post", side_effect=grab("post")), \
         patch.object(httpx, "delete", side_effect=grab("delete")):
        _http_module.get("w", "/status")
        _http_module.post("w", "/jobs/lint", {})
        _http_module.delete("w", "/jobs/1")
    for verb in ("get", "post", "delete"):
        assert (seen[verb] == {"Authorization": f"Bearer {KEY}"}) is sent
        assert sent or not seen[verb]


def test_get_stream_sends_the_credential():
    captured = {}

    class FakeStream:
        def __enter__(self):
            return MagicMock(raise_for_status=MagicMock(), iter_lines=lambda: iter(()))

        def __exit__(self, *a):
            return False

    class FakeClient:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def stream(self, method, url, **kw):
            captured.update(kw, url=url)
            return FakeStream()

    with patch.object(_http_module, "_call_target", return_value=_target("admin", "http://127.0.0.1:17070")), \
         patch.object(httpx, "Client", FakeClient):
        list(_http_module.get_stream("w", "/query/stream", question="q"))
    assert captured["headers"] == {"Authorization": f"Bearer {KEY}"}
    assert captured["url"].startswith("http://127.0.0.1:17070/")


@pytest.mark.parametrize("kind,words", [("env", "SYNTHADOC_API_KEY"), ("admin", "local admin key")])
def test_a_401_names_the_credential_kind_and_never_echoes_the_key(kind, words, capsys):
    err = _make_status_error(401, "GET", "http://127.0.0.1:7070/status")
    err.response.json.return_value = {"detail": f"bad key {KEY}"}
    with patch.object(_http_module, "_call_target", return_value=_target(kind)), \
         patch.object(httpx, "get", side_effect=err):
        with pytest.raises(typer.Exit):
            _http_module.get("w", "/status")
    out = capsys.readouterr()
    text = out.out + out.err
    assert words in text and KEY not in text


def test_a_403_that_is_not_the_middlewares_refusal_keeps_the_servers_message(capsys):
    """A provider quota error or a protected-source refusal is not a credential problem."""
    err = _make_status_error(403, "POST", "http://127.0.0.1:17070/ingest")
    err.response.json.return_value = {"detail": "LLM provider quota or permission error (403)"}
    with patch.object(_http_module, "_call_target", return_value=_target("admin")), \
         patch.object(httpx, "post", side_effect=err):
        with pytest.raises(typer.Exit):
            _http_module.post("w", "/ingest", {})
    out = capsys.readouterr()
    assert "quota" in out.out + out.err and "admin key" not in out.out + out.err


def test_a_not_permitted_403_for_an_env_key_says_the_key_lacks_the_scope(capsys):
    err = _make_status_error(403, "POST", "http://127.0.0.1:7070/jobs/lint")
    err.response.json.return_value = {"detail": "Not permitted"}
    with patch.object(_http_module, "_call_target", return_value=_target("env")), \
         patch.object(httpx, "post", side_effect=err):
        with pytest.raises(typer.Exit):
            _http_module.post("w", "/jobs/lint", {})
    out = capsys.readouterr()
    assert "SYNTHADOC_API_KEY" in out.out + out.err and "scope" in out.out + out.err


def test_a_refusal_without_a_credential_keeps_the_plain_message(capsys):
    err = _make_status_error(401, "GET", "http://127.0.0.1:7070/status")
    with patch.object(_http_module, "_call_target", return_value=_target("none")), \
         patch.object(httpx, "get", side_effect=err):
        with pytest.raises(typer.Exit):
            _http_module.get("w", "/status")
    out = capsys.readouterr()
    assert "401" in out.out + out.err


def test_no_credential_sends_nothing():
    root_cfg = _fake_server_info()[1]
    root_cfg.auth.enforce = True
    with patch.object(_http_module, "_server_info", return_value=("http://127.0.0.1:7070", root_cfg)), \
         patch.object(_http_module, "resolve_wiki_path", return_value="/x"), \
         patch.object(_http_module, "target_for", side_effect=NoCredential("none to send", "fix it")), \
         patch.object(httpx, "post") as post:
        with pytest.raises(typer.Exit):
            _http_module.post("w", "/jobs/lint", {})
    post.assert_not_called()


def test_a_401_with_no_credential_sent_points_at_the_enforce_mismatch(capsys):
    err = _make_status_error(401, "GET", "http://127.0.0.1:7070/status")
    with patch.object(_http_module, "_call_target", return_value=_target("none")),          patch.object(httpx, "get", side_effect=err):
        with pytest.raises(typer.Exit):
            _http_module.get("w", "/status")
    text = "".join(capsys.readouterr())
    assert "sent none" in text and "[auth] enforce" in text and "SYNTHADOC_API_KEY" in text
