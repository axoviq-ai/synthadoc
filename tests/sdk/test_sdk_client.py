# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""synthadoc_sdk against the real server app over TLS, with real keys.

Only the job worker is replaced, so that no model is called and nothing is fetched.
"""
from __future__ import annotations

import asyncio

import pytest

import synthadoc
from synthadoc.auth.store import AuthStore
from synthadoc.integration.http_server import create_app
from synthadoc_sdk import (ApiError, AuthNotEnabled, ConfigurationError, ConnectionFailed,
                           JobStatus, JobTimeout, KeyRejected, PermissionDenied, ServerTooOld,
                           SynthadocClient, SynthadocError)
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
    for name in ("SYNTHADOC_API_KEY", "SYNTHADOC_CA_CERT"):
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
                  KeyRejected, PermissionDenied, ServerTooOld):
        assert issubclass(error, SynthadocError)
