# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Acceptance tests for ``synthadoc.security.integrity`` (interface spec section 5).

Stdlib, ``filelock`` and pytest only, so the lean CI job runs this on every supported
Python version and platform.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from synthadoc.security import integrity, paths
from synthadoc.security.integrity import (
    IntegrityError, load_or_create_key, sign, verify,
)
from synthadoc.security.secret_store import Secret, SecretRef, open_store

REPO = Path(__file__).resolve().parents[3]
KEY = Secret(bytes(range(32)))
OTHER_KEY = Secret(bytes(range(1, 33)))
ENTRY = {"id": "nightly-lint", "op": "lint run --auto-resolve", "cron": "0 3 * * *",
         "enabled": True, "retries": 2, "limits": {"max_pages": 50, "dry_run": False},
         "tags": ["maintenance", "nightly"], "note": None}


# --------------------------------------------------------------------- sign / verify

def test_a_tag_verifies_with_the_same_key():
    tag = sign(ENTRY, key=KEY)
    assert verify(ENTRY, tag, key=KEY) is True


def test_signing_is_deterministic_and_ignores_key_order():
    shuffled = dict(reversed(list(ENTRY.items())))
    shuffled["limits"] = dict(reversed(list(ENTRY["limits"].items())))
    assert sign(shuffled, key=KEY) == sign(ENTRY, key=KEY)


def test_a_tag_is_versioned_lower_case_hex():
    tag = sign(ENTRY, key=KEY)
    version, _, digest = tag.partition(".")
    assert version == "v1" and len(digest) == 64 and digest == digest.lower()
    int(digest, 16)


def test_a_known_tag_is_pinned():
    """Canonicalisation must never change by accident: stored tags would stop verifying."""
    payload = {"b": [1, 2.5, True, None], "a": "café", "c": {"y": 1, "x": {}}}
    expected_body = b'{"a":"caf\\u00e9","b":[1,2.5,true,null],"c":{"x":{},"y":1}}'
    expected = "v1." + hmac.new(KEY.reveal(), b"synthadoc-integrity-v1\0\0" + expected_body,
                                hashlib.sha256).hexdigest()
    assert sign(payload, key=KEY) == expected
    # The same two vectors as literals, so the test also fails if both sides drift together.
    assert expected == "v1.f06d1ac53d2346bb3009c103e51eedc8ae9a3115f098542ae1ed49baca79786c"
    assert sign({"id": "nightly-lint", "op": "lint run", "enabled": True}, key=KEY,
                context="schedule") == \
        "v1.2346e682d3912c3752b322c69ec55559c3b36df7b2b3d64c34c48bfe03ad23f4"


def test_tuples_and_lists_sign_alike_so_a_json_round_trip_still_verifies():
    with_tuple = {"args": ("a", "b"), "n": 1}
    assert sign(with_tuple, key=KEY) == sign({"args": ["a", "b"], "n": 1}, key=KEY)
    round_tripped = json.loads(json.dumps(ENTRY))
    assert verify(round_tripped, sign(ENTRY, key=KEY), key=KEY)


def test_non_ascii_text_signs_the_same_however_the_file_was_encoded():
    payload = {"note": "résumé 中文 \U0001f600"}
    assert verify(json.loads(json.dumps(payload, ensure_ascii=False)),
                  sign(payload, key=KEY), key=KEY)


def test_a_different_key_gives_a_different_tag_that_does_not_verify():
    tag = sign(ENTRY, key=KEY)
    assert sign(ENTRY, key=OTHER_KEY) != tag
    assert verify(ENTRY, tag, key=OTHER_KEY) is False


def test_the_context_separates_what_a_tag_may_be_used_for():
    schedule = sign(ENTRY, key=KEY, context="schedule")
    assert schedule != sign(ENTRY, key=KEY)
    assert schedule != sign(ENTRY, key=KEY, context="live_sources")
    assert verify(ENTRY, schedule, key=KEY, context="schedule") is True
    assert verify(ENTRY, schedule, key=KEY, context="live_sources") is False
    assert verify(ENTRY, schedule, key=KEY) is False


@pytest.mark.parametrize("context", ["a\0", "\0", "a\0b", None, 5, b"schedule"])
def test_a_context_that_could_blur_the_separator_is_refused(context):
    with pytest.raises(IntegrityError):
        sign({"x": 1}, key=KEY, context=context)
    with pytest.raises(IntegrityError):
        verify({"x": 1}, "v1." + "0" * 64, key=KEY, context=context)


# ---------------------------------------------------------------------------- tamper

def _mutations():
    yield "value changed", {**ENTRY, "op": "lint run --auto-resolve; rm -rf /"}
    yield "field added", {**ENTRY, "extra": 1}
    yield "field removed", {k: v for k, v in ENTRY.items() if k != "cron"}
    yield "field renamed", {("operation" if k == "op" else k): v for k, v in ENTRY.items()}
    yield "bool to int", {**ENTRY, "enabled": 1}
    yield "int to string", {**ENTRY, "retries": "2"}
    yield "int to float", {**ENTRY, "retries": 2.0}
    yield "none to empty", {**ENTRY, "note": ""}
    yield "list reordered", {**ENTRY, "tags": ["nightly", "maintenance"]}
    yield "nested changed", {**ENTRY, "limits": {"max_pages": 51, "dry_run": False}}
    yield "nested added", {**ENTRY, "limits": {**ENTRY["limits"], "x": 1}}
    yield "case changed", {**ENTRY, "id": "Nightly-lint"}
    yield "whitespace added", {**ENTRY, "op": "lint run --auto-resolve "}
    yield "lookalike character", {**ENTRY, "id": "nightly-lіnt"}     # Cyrillic i


@pytest.mark.parametrize("label, changed", list(_mutations()), ids=[m[0] for m in _mutations()])
def test_any_change_to_the_payload_is_detected(label, changed):
    assert verify(changed, sign(ENTRY, key=KEY), key=KEY) is False


def test_a_payload_that_looks_the_same_but_is_not_does_not_collide():
    assert sign({"a": [1, 2]}, key=KEY) != sign({"a": 12}, key=KEY)
    assert sign({"a": "1,2"}, key=KEY) != sign({"a": [1, 2]}, key=KEY)
    assert sign({"a": {"b": 1}}, key=KEY) != sign({"a.b": 1}, key=KEY)


# ------------------------------------------------------------------ bad tags and input

@pytest.mark.parametrize("tag", [
    "", " ", "v1.", "v1", "v2." + "0" * 64, "V1." + "0" * 64, "v1." + "0" * 63,
    "v1." + "0" * 65, "v1." + "g" * 64, "é" * 70, None, 5, b"v1." + b"0" * 64, ["v1"],
    "v1." + "A" * 64,
])
def test_a_malformed_tag_is_false_and_never_raises(tag):
    assert verify(ENTRY, tag, key=KEY) is False


def test_the_upper_case_form_of_a_valid_tag_is_not_accepted():
    tag = sign(ENTRY, key=KEY)
    assert verify(ENTRY, tag.upper().replace("V1.", "v1."), key=KEY) is False


@pytest.mark.parametrize("bad", [
    {1: "int key"}, {"a": float("nan")}, {"a": float("inf")}, {"a": {1, 2}},
    {"a": b"bytes"}, {"a": object()}, {"a": {"b": {None: 1}}},
])
def test_a_payload_that_json_cannot_hold_exactly_is_refused_by_sign(bad):
    with pytest.raises(IntegrityError):
        sign(bad, key=KEY)


@pytest.mark.parametrize("bad", ["text", 5, None, ["a"], b"x"])
def test_the_payload_must_be_a_mapping(bad):
    with pytest.raises(IntegrityError):
        sign(bad, key=KEY)
    assert verify(bad, "v1." + "0" * 64, key=KEY) is False


def test_a_payload_nested_too_deeply_is_refused_not_a_crash():
    deep: dict = {}
    node = deep
    for _ in range(5000):
        node["x"] = {}
        node = node["x"]
    with pytest.raises(IntegrityError):
        sign(deep, key=KEY)
    assert verify(deep, "v1." + "0" * 64, key=KEY) is False


def test_verify_says_false_for_a_payload_sign_would_refuse():
    assert verify({"a": float("nan")}, sign(ENTRY, key=KEY), key=KEY) is False


@pytest.mark.parametrize("key", [Secret(b""), Secret(b"short"), Secret(b"x" * 15)])
def test_a_weak_key_is_refused_for_both_operations(key):
    with pytest.raises(IntegrityError):
        sign(ENTRY, key=key)
    with pytest.raises(IntegrityError):
        verify(ENTRY, "v1." + "0" * 64, key=key)


@pytest.mark.parametrize("key", [b"x" * 32, "x" * 32, None])
def test_the_key_must_be_a_secret(key):
    with pytest.raises(IntegrityError):
        sign(ENTRY, key=key)


def test_comparison_is_constant_time(monkeypatch):
    calls = []
    real = integrity.hmac.compare_digest
    monkeypatch.setattr(integrity.hmac, "compare_digest",
                        lambda a, b: (calls.append(1), real(a, b))[1])
    verify(ENTRY, sign(ENTRY, key=KEY), key=KEY)
    assert calls


def test_errors_and_tags_never_contain_the_key():
    with pytest.raises(IntegrityError) as info:
        sign({"a": float("nan")}, key=KEY)
    assert KEY.reveal().hex() not in str(info.value) + info.value.detail + info.value.hint
    assert KEY.reveal().hex() not in sign(ENTRY, key=KEY)
    assert "Secret(***)" == repr(KEY)


def test_the_error_message_is_generic_and_the_detail_is_separate():
    with pytest.raises(IntegrityError) as info:
        sign({"op": float("nan")}, key=KEY)
    assert "op" not in str(info.value) and "op" in info.value.detail


# ------------------------------------------------------------------- load_or_create_key

@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    h = tmp_path / "home"
    monkeypatch.setenv("SYNTHADOC_HOME", str(h))
    return h


@pytest.fixture
def wiki(tmp_path) -> Path:
    w = tmp_path / "wikis" / "w1"
    w.mkdir(parents=True)
    return w


@pytest.fixture
def wiki_id(wiki, home) -> str:
    return paths.ensure_wiki_id(wiki)


@pytest.fixture
def store(wiki, home, wiki_id):
    return open_store(wiki_root=wiki)


def key_ref(wiki_id: str) -> SecretRef:
    return SecretRef("auth", wiki_id, "schedule-hmac")


def test_a_missing_key_is_created_with_256_random_bits(store, wiki_id):
    key = load_or_create_key(store, key_ref(wiki_id))
    assert isinstance(key, Secret) and len(key.reveal()) == 32
    assert key.reveal() != bytes(32)


def test_the_key_is_stored_so_the_next_call_returns_the_same_one(store, wiki_id):
    first = load_or_create_key(store, key_ref(wiki_id))
    assert store.get(key_ref(wiki_id)) == first
    assert load_or_create_key(store, key_ref(wiki_id)) == first


def test_a_new_store_object_finds_the_same_key(wiki, store, wiki_id):
    first = load_or_create_key(store, key_ref(wiki_id))
    assert load_or_create_key(open_store(wiki_root=wiki), key_ref(wiki_id)) == first


def test_different_refs_get_different_keys(store, wiki_id):
    a = load_or_create_key(store, SecretRef("auth", wiki_id, "schedule-hmac"))
    b = load_or_create_key(store, SecretRef("auth", wiki_id, "live-sources-hmac"))
    assert a != b


def test_a_tag_made_with_the_created_key_verifies_after_reload(wiki, store, wiki_id):
    tag = sign(ENTRY, key=load_or_create_key(store, key_ref(wiki_id)))
    assert verify(ENTRY, tag, key=load_or_create_key(open_store(wiki_root=wiki), key_ref(wiki_id)))


def test_threads_racing_to_create_the_key_all_get_one_key(wiki, wiki_id):
    results, errors = [], []
    start = threading.Barrier(8)

    def run():
        try:
            start.wait(10)
            results.append(load_or_create_key(open_store(wiki_root=wiki), key_ref(wiki_id)).reveal())
        except BaseException as exc:                 # noqa: BLE001
            errors.append(repr(exc))

    threads = [threading.Thread(target=run) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert errors == [] and len(results) == 8 and len(set(results)) == 1


def test_processes_racing_to_create_the_key_all_get_one_key(wiki, home, wiki_id):
    code = (
        "import sys\n"
        "from synthadoc.security.secret_store import SecretRef, open_store\n"
        "from synthadoc.security.integrity import load_or_create_key\n"
        f"s = open_store(wiki_root=r'{wiki}')\n"
        f"print(load_or_create_key(s, SecretRef('auth', '{wiki_id}', 'schedule-hmac'))"
        ".reveal().hex())\n"
    )
    env = dict(os.environ, SYNTHADOC_HOME=str(home), PYTHONPATH=str(REPO))
    children = [subprocess.Popen([sys.executable, "-c", code], cwd=REPO, env=env,
                                 stdout=subprocess.PIPE, text=True, encoding="utf-8")
                for _ in range(4)]
    outputs = []
    for child in children:
        out, _ = child.communicate(timeout=120)
        assert child.returncode == 0
        outputs.append(out.strip())
    assert len(set(outputs)) == 1 and len(outputs[0]) == 64


def test_an_existing_key_that_is_too_short_is_refused_and_left_alone(store, wiki_id):
    store.put(key_ref(wiki_id), b"too-short")
    with pytest.raises(IntegrityError):
        load_or_create_key(store, key_ref(wiki_id))
    assert store.get(key_ref(wiki_id)).reveal() == b"too-short"


def test_a_read_only_store_with_the_key_serves_it(monkeypatch, wiki_id):
    monkeypatch.setenv("SYNTHADOC_SECRET_AUTH_SCHEDULE_HMAC", "k" * 40)
    key = load_or_create_key(open_store(backend="env"), key_ref(wiki_id))
    assert key.reveal() == b"k" * 40


def test_a_read_only_store_without_the_key_is_an_error_not_a_silent_key(monkeypatch, wiki_id):
    monkeypatch.delenv("SYNTHADOC_SECRET_AUTH_SCHEDULE_HMAC", raising=False)
    monkeypatch.delenv("SYNTHADOC_SECRET_AUTH_SCHEDULE_HMAC_FILE", raising=False)
    with pytest.raises(IntegrityError) as info:
        load_or_create_key(open_store(backend="env"), key_ref(wiki_id))
    assert "SYNTHADOC_SECRET_AUTH_SCHEDULE_HMAC" not in str(info.value)


def test_the_key_never_appears_in_logs(store, wiki_id, caplog):
    with caplog.at_level("DEBUG"):
        key = load_or_create_key(store, key_ref(wiki_id))
        sign(ENTRY, key=key)
    assert key.reveal().hex() not in caplog.text
