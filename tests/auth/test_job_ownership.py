# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
"""A job belongs to its submitter; an operator or admin sees every job. Every read path
filters the same way (step 8, 4.6) — not only the two HTTP routes."""
from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from synthadoc.auth import keys
from synthadoc.auth.store import AuthStore
from synthadoc.integration.http_server import create_app

def _bearer(store, name, role):
    return {"Authorization": "Bearer " + store.create_key(
        name, keys.scopes_for_role(role), role=role).key}


@pytest.fixture
def four_keys(tmp_wiki, tmp_path_factory, monkeypatch):
    """(client, a, b, operator, admin): two contributors, an operator, an administrator,
    enforcement on."""
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    config = tmp_wiki / ".synthadoc" / "config.toml"
    config.write_text((config.read_text() if config.exists() else "") + "\n[auth]\nenforce = true\n")
    store = AuthStore.open(tmp_wiki)
    heads = [_bearer(store, "a", "contributor"), _bearer(store, "b", "contributor"),
             _bearer(store, "op", "operator"), _bearer(store, "root", "admin")]
    with TestClient(create_app(wiki_root=tmp_wiki), base_url="http://localhost:7070") as client:
        yield (client, *heads, store)


def _enqueue(client, headers, source="https://example.com/doc"):
    resp = client.post("/jobs/ingest", json={"source": source}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["job_id"]


def test_a_job_is_visible_to_its_submitter_and_to_operators_only(four_keys):
    client, a, b, op, admin, _store = four_keys
    job_id = _enqueue(client, a)

    assert [j["id"] for j in client.get("/jobs", headers=a).json()] == [job_id]
    assert client.get("/jobs", headers=b).json() == []
    assert job_id in [j["id"] for j in client.get("/jobs", headers=op).json()]
    assert job_id in [j["id"] for j in client.get("/jobs", headers=admin).json()]

    assert client.get(f"/jobs/{job_id}", headers=a).status_code == 200
    assert client.get(f"/jobs/{job_id}", headers=op).status_code == 200
    assert client.get(f"/jobs/{job_id}", headers=admin).status_code == 200


def test_a_foreign_job_looks_like_an_unknown_one(four_keys):
    """Both branches raise the exact same 404 shape — ``Job {id!r} not found`` — so a
    response alone cannot say whether an id exists and belongs to someone else, or
    never existed at all; only the echoed id (which the caller already supplied)
    differs between the two cases below, not the shape or wording."""
    client, a, b, _op, _admin, _store = four_keys
    job_id = _enqueue(client, a)

    foreign = client.get(f"/jobs/{job_id}", headers=b)
    unknown = client.get("/jobs/does-not-exist", headers=b)
    assert foreign.status_code == unknown.status_code == 404
    assert foreign.json() == {"detail": f"Job {job_id!r} not found"}
    assert unknown.json() == {"detail": "Job 'does-not-exist' not found"}
    assert client.get(f"/jobs/{job_id}", headers=a).status_code == 200


def test_own_listing_includes_the_submitter_field(four_keys):
    """There is no reason to hide a caller's own identity from themselves (4.6)."""
    client, a, _b, _op, _admin, _store = four_keys
    job_id = _enqueue(client, a)
    own = next(j for j in client.get("/jobs", headers=a).json() if j["id"] == job_id)
    assert own["submitter"].startswith("api_key:")


def test_status_counts_reflect_only_visible_jobs(four_keys):
    client, a, b, _op, admin, _store = four_keys
    _enqueue(client, a)
    _enqueue(client, a, "https://example.com/doc2")
    _enqueue(client, b, "https://example.com/doc3")

    a_status = client.get("/status", headers=a).json()
    assert a_status["jobs_pending"] == 2 and a_status["jobs_total"] == 2

    admin_status = client.get("/status", headers=admin).json()
    assert admin_status["jobs_pending"] == 3 and admin_status["jobs_total"] == 3


def test_null_submitter_job_is_operator_admin_only(four_keys, tmp_wiki):
    """A row from before this migration (NULL submitter) is nobody's own — operator/
    admin-only, not 'visible to everyone' (4.1/4.6's fixed contradiction)."""
    client, a, _b, op, admin, _store = four_keys
    job_id = _enqueue(client, a)
    db_path = tmp_wiki / ".synthadoc" / "jobs.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE jobs SET submitter=NULL WHERE id=?", (job_id,))
    conn.commit()
    conn.close()

    assert client.get(f"/jobs/{job_id}", headers=a).status_code == 404
    assert client.get("/jobs", headers=a).json() == []
    assert client.get(f"/jobs/{job_id}", headers=op).status_code == 200
    assert client.get(f"/jobs/{job_id}", headers=admin).status_code == 200


def test_disabled_submitters_pending_job_still_runs(four_keys):
    """A job queued before its submitter was disabled keeps running — it was
    authorized at submit time, and nothing cancels it on disable (confirmed,
    Peter 2026-12-03; 4.6's last bullet). An operator can still cancel it manually
    if that's wrong for the situation — this only confirms there's no automatic
    cancellation wired to key revocation."""
    client, a, _b, op, admin, store = four_keys
    job_id = _enqueue(client, a)
    revoked = store.revoke_key("a")
    assert revoked is not None and revoked[1] is True  # actually changed, not already revoked

    # The job itself is untouched — still pending, not auto-cancelled.
    job = next(j for j in client.get("/jobs", headers=admin).json() if j["id"] == job_id)
    assert job["status"] == "pending"

    # a's own key no longer authenticates at all (401, not 404) — expected and
    # unrelated to the job itself, which an operator can still read and cancel.
    assert client.get(f"/jobs/{job_id}", headers=a).status_code == 401
    assert client.get(f"/jobs/{job_id}", headers=op).status_code == 200
    assert client.post("/jobs/cancel-pending", headers=op).status_code == 200


def test_enforcement_off_everyone_sees_every_job(tmp_wiki):
    """Off, every job is local:local's and the one local caller sees everything, same
    as before step 8 (confirmed, Peter 2026-12-03)."""
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        created = client.post("/jobs/ingest", json={"source": "https://example.com/doc"})
        assert created.status_code == 200
        job_id = created.json()["job_id"]
        listing = client.get("/jobs").json()
        one = client.get(f"/jobs/{job_id}")
    assert [j["id"] for j in listing] == [job_id]
    assert listing[0]["submitter"] == "local:local"
    assert one.status_code == 200
