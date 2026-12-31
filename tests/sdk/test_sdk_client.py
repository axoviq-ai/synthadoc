# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""synthadoc_sdk against the real server app over TLS, with real keys.

Only the job worker is replaced, so that no model is called and nothing is fetched.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

import synthadoc
from synthadoc.auth.store import AuthStore
from synthadoc.integration.http_server import create_app
from synthadoc_sdk import (ApiError, AuthNotEnabled, ConfigurationError, ConnectionFailed,
                           Job, JobStatus, JobTimeout, KeyRejected, PermissionDenied,
                           ResponseTimeout, ServerTooOld, SynthadocClient, SynthadocError)
from tests.security.tls_fixtures import free_port, make_tls_pair, serve_in_thread

STAGED = {"pages_created": ["policy"], "pages_updated": [], "pages_flagged": [],
          "pages_staged": ["policy"], "cost_usd": 0.02}


async def _fake_worker(orch, session_state, audit_db):
    """Finishes jobs by the last part of the source; "/hang" jobs stay running."""
    while True:
        job = await orch.queue.dequeue()
        if job is None:
            await asyncio.sleep(0.01)
            continue
        source = job.payload["source"]
        if source.endswith("/hang"):
            continue
        if source.endswith("/same"):
            await orch.queue.skip(job.id, "unchanged")
        elif source.endswith("/broken"):
            await orch.queue.fail_permanent(job.id, "could not fetch")
        else:
            await orch.queue.complete(job.id, result=STAGED)


@pytest.fixture(autouse=True)
def environment(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("sdk-home") / "home"))
    for name in ("SYNTHADOC_API_KEY", "SYNTHADOC_CA_CERT", "HTTPS_PROXY", "https_proxy",
                 "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("synthadoc.integration.http_server._worker_loop", _fake_worker)
    monkeypatch.setattr(synthadoc, "__version__", "1.6.1")


@pytest.fixture
def certificate(tmp_path_factory):
    return make_tls_pair(tmp_path_factory.mktemp("sdk-tls"))


def _config(wiki, text):
    path = wiki / ".synthadoc" / "config.toml"
    path.write_text((path.read_text() if path.exists() else "") + text)


@pytest.fixture
def server(tmp_wiki, certificate):
    """(url, ca_cert, {role: key}) for a wiki with sign-in on."""
    _config(tmp_wiki, "\n[auth]\nenforce = true\n")
    store = AuthStore.open(tmp_wiki)
    scopes = {"viewer": ("read",), "contributor": ("read", "write")}
    keys = {role: store.create_key(role, s, role=role).key for role, s in scopes.items()}
    cert, key = certificate
    with serve_in_thread(create_app(wiki_root=tmp_wiki), cert=cert, key=key) as port:
        yield f"https://127.0.0.1:{port}", cert, keys


@pytest.fixture
def connect(server):
    url, cert, keys = server
    opened = []

    def make(role="contributor", **kwargs):
        kwargs.setdefault("key", keys[role])
        kwargs.setdefault("ca_cert", cert)
        opened.append(SynthadocClient(url, **kwargs))
        return opened[-1]
    yield make
    for client in opened:
        client.close()


def test_check_access_says_who_the_key_is(connect):
    access = connect().check_access(needs="write")
    assert (access.role, access.scopes) == ("contributor", frozenset({"read", "write"}))


def test_the_key_and_certificate_can_come_from_the_environment(server, monkeypatch):
    url, cert, keys = server
    monkeypatch.setenv("SYNTHADOC_API_KEY", keys["viewer"] + "\n")
    monkeypatch.setenv("SYNTHADOC_CA_CERT", str(cert))
    with SynthadocClient(url) as client:
        assert client.check_access().role == "viewer"


def test_ingest_and_wait_returns_what_was_staged(connect):
    client = connect()
    job = client.ingest("https://example.com/policy")
    assert job.status == JobStatus.PENDING and not job.done
    job = client.wait(job.id, poll=0.02, timeout=10)
    assert job.done and job.succeeded and not job.skipped
    assert job.pages_created == job.pages_staged == ["policy"]
    assert job.pages_written_live == [] and job.cost_usd == 0.02


@pytest.mark.parametrize("source,status,error", [
    ("same", JobStatus.SKIPPED, "unchanged"), ("broken", JobStatus.DEAD, "could not fetch")])
def test_a_job_that_did_not_complete_is_returned_not_raised(connect, source, status, error):
    client = connect()
    job = client.wait(client.ingest(f"https://example.com/{source}").id, poll=0.02, timeout=10)
    assert job.done and not job.succeeded and job.skipped == (status == JobStatus.SKIPPED)
    assert job.status == status and error in job.error and job.pages_staged == []


def test_refresh_queues_a_refresh(connect):
    client = connect()
    job = client.wait(client.refresh("https://example.com/policy").id, poll=0.02, timeout=10)
    assert job.raw["payload"]["refresh"] is True


def test_refresh_is_refused_by_an_older_server(connect, monkeypatch):
    monkeypatch.setattr(synthadoc, "__version__", "1.6.0")
    with pytest.raises(ServerTooOld, match=r"1\.6\.1.*1\.6\.0"):
        connect().refresh("https://example.com/policy")


def test_refresh_takes_a_url(connect):
    with pytest.raises(ConfigurationError, match="URL"):
        connect().refresh("raw_sources/notes.txt")


def test_wait_gives_up_and_names_the_job(connect):
    client = connect()
    job = client.ingest("https://example.com/hang")
    with pytest.raises(JobTimeout, match=job.id) as caught:
        client.wait(job.id, poll=0.02, timeout=0.1)
    assert caught.value.job_id == job.id


def test_pages_awaiting_review(connect, tmp_wiki):
    folder = tmp_wiki / "wiki" / "candidates"
    folder.mkdir(parents=True)
    (folder / "rates.md").write_text("---\ntitle: Rates\nconfidence: medium\n---\nText\n",
                                     encoding="utf-8")
    [page] = connect().pages_awaiting_review()
    assert (page.slug, page.title, page.replaces_existing) == ("rates", "Rates", False)
    with pytest.raises(PermissionDenied, match="contributor"):
        connect("viewer").pages_awaiting_review()


def test_a_viewer_key_cannot_ingest_and_is_told_why(connect):
    client = connect("viewer")
    with pytest.raises(PermissionDenied) as caught:
        client.ingest("https://example.com/policy")
    message = str(caught.value)
    assert "'write'" in message and "'read'" in message and "contributor" in message


def test_check_access_reports_a_missing_permission(connect):
    with pytest.raises(PermissionDenied, match="operator"):
        connect().check_access(needs="operate")


def test_a_permission_that_does_not_exist_is_a_mistake(connect):
    with pytest.raises(ConfigurationError, match="wirte"):
        connect().check_access(needs="wirte")


def test_an_unknown_key_is_rejected_without_being_repeated(connect):
    with pytest.raises(KeyRejected) as caught:
        connect(key="sk_CANARY").ingest("https://example.com/policy")
    assert "CANARY" not in str(caught.value)


def test_an_unknown_job_is_an_api_error(connect):
    with pytest.raises(ApiError) as caught:
        connect().job("nope")
    assert caught.value.status == 404


def test_a_server_with_sign_in_off_is_refused_before_anything_is_sent(tmp_wiki, certificate):
    cert, key = certificate
    with serve_in_thread(create_app(wiki_root=tmp_wiki), cert=cert, key=key) as port:
        with SynthadocClient(f"https://127.0.0.1:{port}", key="any", ca_cert=cert) as client:
            with pytest.raises(AuthNotEnabled, match="enforce = true"):
                client.ingest("https://example.com/policy")
    assert asyncio.run(_jobs(tmp_wiki)) == []


async def _jobs(wiki):
    from synthadoc.core.queue import JobQueue
    queue = JobQueue(wiki / ".synthadoc" / "jobs.db")
    await queue.init()
    return await queue.list_jobs()


def test_an_untrusted_certificate_is_a_connection_failure(connect):
    with pytest.raises(ConnectionFailed, match="SYNTHADOC_CA_CERT"):
        connect(ca_cert=None).check_access()


def test_a_certificate_that_was_given_is_not_asked_for_again(tmp_wiki, tmp_path, monkeypatch):
    # The certificate lists "localhost" only, and the client connects by an IP address.
    cert, key = make_tls_pair(tmp_path / "narrow", names=("localhost",))
    _config(tmp_wiki, "\n[auth]\nenforce = true\n")
    with serve_in_thread(create_app(wiki_root=tmp_wiki), cert=cert, key=key) as port:
        with SynthadocClient(f"https://127.0.0.1:{port}", key="any", ca_cert=cert) as client:
            with pytest.raises(ConnectionFailed) as caught:
                client.check_access()
    message = str(caught.value)
    assert "address in the URL must be one the certificate lists" in message
    assert "pass ca_cert=" not in message


def test_a_mismatched_address_is_explained_even_without_a_certificate(tmp_wiki, tmp_path):
    cert, key = make_tls_pair(tmp_path / "narrow", names=("localhost",))
    with serve_in_thread(create_app(wiki_root=tmp_wiki), cert=cert, key=key) as port:
        with SynthadocClient(f"https://127.0.0.1:{port}", key="any") as client:
            with pytest.raises(ConnectionFailed, match="SYNTHADOC_CA_CERT"):
                client.check_access()


def test_a_proxy_variable_is_named_when_the_connection_fails(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", f"http://user:secret@127.0.0.1:{free_port()}")
    with SynthadocClient(f"https://127.0.0.1:{free_port()}", key="any") as client:
        with pytest.raises(ConnectionFailed) as caught:
            client.check_access()
    message = str(caught.value)
    assert "HTTPS_PROXY" in message and "NO_PROXY" in message
    assert "secret" not in message


def test_no_proxy_hint_when_the_host_is_excluded_from_the_proxy(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{free_port()}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with SynthadocClient(f"https://127.0.0.1:{free_port()}", key="any") as client:
        with pytest.raises(ConnectionFailed) as caught:
            client.check_access()
    assert "proxy" not in str(caught.value).lower()


def test_no_server_is_a_connection_failure():
    with SynthadocClient(f"https://127.0.0.1:{free_port()}", key="any") as client:
        with pytest.raises(ConnectionFailed):
            client.check_access()


@pytest.mark.parametrize("url", ["http://wiki.example.com", "wiki.example.com", "https://"])
def test_only_https_addresses_are_accepted(url):
    with pytest.raises(ConfigurationError, match="https"):
        SynthadocClient(url, key="any")


def test_no_key_names_the_variable():
    with pytest.raises(ConfigurationError, match="SYNTHADOC_API_KEY"):
        SynthadocClient("https://wiki.example.com")


@pytest.mark.parametrize("key", ["sk_CANARY\r\nX: 1", "sk_CANARY two", "sk_CANARYé"])
def test_a_malformed_key_is_refused_without_being_repeated(key):
    with pytest.raises(ConfigurationError) as caught:
        SynthadocClient("https://wiki.example.com", key=key)
    assert "CANARY" not in str(caught.value)


def test_a_certificate_file_that_cannot_be_read(tmp_path):
    with pytest.raises(ConfigurationError, match="missing.pem"):
        SynthadocClient("https://wiki.example.com", key="any", ca_cert=tmp_path / "missing.pem")


def test_every_error_is_a_synthadoc_error():
    for error in (ApiError, AuthNotEnabled, ConfigurationError, ConnectionFailed, JobTimeout,
                  ResponseTimeout,
                  KeyRejected, PermissionDenied, ServerTooOld):
        assert issubclass(error, SynthadocError)


def _payload(client, job):
    return client.wait(job.id, poll=0.02, timeout=10).raw["payload"]


def test_ingest_sends_the_options_given(connect, tmp_wiki):
    store = AuthStore.open(tmp_wiki)
    key = store.create_key("boss", ("read", "write", "operate"), role="operator").key
    client = connect(key=key)
    sent = _payload(client, client.ingest("https://example.com/policy", force=True,
                                          max_source_chars=35_326, max_results=7))
    assert (sent["force"], sent["max_source_chars"], sent["max_results"]) == (True, 35_326, 7)


def test_ingest_leaves_unset_options_to_the_server(connect):
    client = connect()
    sent = _payload(client, client.ingest("https://example.com/policy"))
    assert not sent.get("force")
    assert "max_source_chars" not in sent and "max_results" not in sent


def test_forcing_needs_the_operator_role_and_nothing_is_queued(connect, tmp_wiki):
    with pytest.raises(PermissionDenied, match=r"force=True.*'operate'.*operator"):
        connect().ingest("https://example.com/policy", force=True)
    assert asyncio.run(_jobs(tmp_wiki)) == []


def test_ingest_options_must_be_named(connect):
    with pytest.raises(TypeError):
        connect().ingest("https://example.com/policy", True)


def test_refresh_takes_a_source_size_limit(connect):
    client = connect()
    sent = _payload(client, client.refresh("https://example.com/policy", max_source_chars=900))
    assert sent["refresh"] is True and sent["max_source_chars"] == 900


@pytest.fixture
def asked(monkeypatch):
    """Answers queries without a model and records what the server was asked."""
    calls = []

    async def query(self, question, timeout_seconds=60, **rights):
        calls.append((question, timeout_seconds))
        return SimpleNamespace(answer=f"answer {len(calls)}", citations=["policy"],
                               knowledge_gap=False, suggested_searches=["rates"],
                               cacheable=True, routing_warning="")
    monkeypatch.setattr("synthadoc.core.orchestrator.Orchestrator.query", query)
    return calls


def test_query_returns_the_answer_and_its_sources(connect, asked):
    answer = connect("viewer").query("What is the policy rate?", timeout_seconds=30)
    assert (answer.answer, answer.citations) == ("answer 1", ["policy"])
    assert answer.suggested_searches == ["rates"] and not answer.knowledge_gap
    assert answer.routing_warning == "" and answer.raw["cacheable"] is True
    assert asked == [("What is the policy rate?", 30)]


def test_query_can_skip_the_cached_answer(connect, asked):
    client = connect("viewer")
    assert client.query("Same?").answer == client.query("Same?").answer == "answer 1"
    assert client.query("Same?", no_cache=True).answer == "answer 2"


def test_query_waits_longer_than_the_server_does(connect, asked, monkeypatch):
    client = connect("viewer")
    client.check_access()
    seen = []
    send = client._http.request
    monkeypatch.setattr(client._http, "request",
                        lambda *a, **k: seen.append(k.get("timeout")) or send(*a, **k))
    client.query("a", timeout_seconds=600)
    client.query("b", timeout_seconds=0)          # 0: the server sets no limit
    assert seen[0].read > 600 and seen[1].read is None


def test_a_rate_limited_query_is_not_repeated(connect, monkeypatch):
    """A repeat would spend model calls; only a full job queue is worth retrying."""
    client = connect("viewer")
    client.check_access()
    seen = []

    def limited(*_args, **_kwargs):
        seen.append(1)
        return httpx.Response(429, json={"detail": "model rate limit"},
                              request=httpx.Request("POST", "https://x/query"))
    monkeypatch.setattr(client._http, "request", limited)
    with pytest.raises(ApiError, match="model rate limit"):
        client.query("again?")
    assert len(seen) == 1


def _record_requests(client, monkeypatch):
    """The (method, path) of everything the client sends from here on."""
    seen = []
    send = client._http.request

    def request(method, url, **kwargs):
        seen.append((method, str(url)))
        return send(method, url, **kwargs)
    monkeypatch.setattr(client._http, "request", request)
    return seen


def test_refresh_asks_for_the_server_version_once(connect, monkeypatch):
    client = connect()
    seen = _record_requests(client, monkeypatch)
    client.refresh("https://example.com/policy")
    client.refresh("https://example.com/other")
    assert seen.count(("GET", "/status")) == 1


def test_an_upgraded_server_is_noticed_without_a_new_client(connect, monkeypatch):
    client = connect()
    monkeypatch.setattr(synthadoc, "__version__", "1.6.0")
    with pytest.raises(ServerTooOld):
        client.refresh("https://example.com/policy")
    monkeypatch.setattr(synthadoc, "__version__", "1.6.1")
    assert client.refresh("https://example.com/policy").id


@pytest.mark.parametrize("job_id, sent", [("a?b=1", "/jobs/a%3Fb%3D1"),
                                          ("a#b", "/jobs/a%23b"),
                                          ("a/../status", "/jobs/a%2F..%2Fstatus")])
def test_a_job_id_stays_one_part_of_the_address(connect, monkeypatch, job_id, sent):
    client = connect()
    client.check_access()
    seen = _record_requests(client, monkeypatch)
    with pytest.raises(SynthadocError):          # no such job, or no such address
        client.job(job_id)
    assert seen == [("GET", sent)]


def test_a_slow_answer_is_not_reported_as_an_unreachable_server(connect, monkeypatch):
    client = connect("viewer")
    client.check_access()

    def slow(method, url, **kwargs):
        raise httpx.ReadTimeout("timed out")
    monkeypatch.setattr(client._http, "request", slow)
    with pytest.raises(ResponseTimeout, match="did not answer in time.*may still") as caught:
        client.query("slow?")
    assert not isinstance(caught.value, ConnectionFailed)


def test_a_state_the_client_does_not_know_is_not_finished(connect, monkeypatch):
    client = connect()
    client.check_access()

    def paused(method, url, **kwargs):
        return httpx.Response(200, json={"id": "j1", "status": "paused"},
                              request=httpx.Request(method, "https://x/jobs/j1"))
    monkeypatch.setattr(client._http, "request", paused)
    assert client.job("j1").done is False
    with pytest.raises(JobTimeout, match="still paused"):
        client.wait("j1", timeout=0.05, poll=0.01)


def test_the_client_knows_which_of_the_servers_states_are_final():
    from synthadoc.core.queue import JobStatus as ServerStatus
    assert {s.value: s.is_terminal for s in ServerStatus} == {
        s.value: Job("j", s).done for s in JobStatus}
