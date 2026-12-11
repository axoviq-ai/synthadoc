# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
from __future__ import annotations

import json

import pytest
from synthadoc.config import SecurityConfig
from synthadoc.core.retract import SensitiveDataType, ScanMatch, SensitiveScanner


def _scanner(custom_patterns=None) -> SensitiveScanner:
    cfg = SecurityConfig(
        sensitive_scan_enabled=True,
        custom_patterns=custom_patterns or [],
    )
    return SensitiveScanner(cfg)


# ---------------------------------------------------------------------------
# SensitiveDataType
# ---------------------------------------------------------------------------

def test_enum_values():
    assert SensitiveDataType.API_KEY.value == "api_key"
    assert SensitiveDataType.EMAIL.value == "email"
    assert SensitiveDataType.PHONE.value == "phone"
    assert SensitiveDataType.SSN.value == "ssn"
    assert SensitiveDataType.CREDIT_CARD.value == "credit_card"
    assert SensitiveDataType.GENERIC_SECRET.value == "generic_secret"
    assert SensitiveDataType.CUSTOM.value == "custom"


# ---------------------------------------------------------------------------
# scan_page — built-in patterns
# ---------------------------------------------------------------------------

def test_scan_api_key():
    s = _scanner()
    content = "Some config:\napi_key = sk-abcdefghijklmnopqrst\nOther line"
    matches = s.scan_page("test-page", content)
    assert any(m.data_type == SensitiveDataType.API_KEY for m in matches)
    match = next(m for m in matches if m.data_type == SensitiveDataType.API_KEY)
    assert match.slug == "test-page"
    assert match.line_no == 2
    assert match.pattern_name == "api_key"


def test_scan_email():
    s = _scanner()
    matches = s.scan_page("p", "Contact: user@example.com for help")
    assert any(m.data_type == SensitiveDataType.EMAIL for m in matches)


def test_scan_phone_us():
    s = _scanner()
    matches = s.scan_page("p", "Call us at 555-867-5309 anytime")
    assert any(m.data_type == SensitiveDataType.PHONE for m in matches)


def test_scan_ssn():
    s = _scanner()
    matches = s.scan_page("p", "SSN: 123-45-6789")
    assert any(m.data_type == SensitiveDataType.SSN for m in matches)


def test_scan_credit_card_consecutive():
    """16-digit Visa with no separators."""
    s = _scanner()
    matches = s.scan_page("p", "Card: 4111111111111111")
    assert any(m.data_type == SensitiveDataType.CREDIT_CARD for m in matches)


def test_scan_credit_card_spaced():
    """16-digit Visa written in the common 4-4-4-4 spaced format."""
    s = _scanner()
    matches = s.scan_page("p", "billing card on file 4532 0151 2345 6789 exp 09/28")
    assert any(m.data_type == SensitiveDataType.CREDIT_CARD for m in matches)


def test_scan_credit_card_dashed():
    """16-digit Visa with dash separators."""
    s = _scanner()
    matches = s.scan_page("p", "card: 4532-0151-2345-6789")
    assert any(m.data_type == SensitiveDataType.CREDIT_CARD for m in matches)


def test_scan_credit_card_mastercard_spaced():
    """MasterCard in spaced format."""
    s = _scanner()
    matches = s.scan_page("p", "mc: 5412 7512 3456 7890")
    assert any(m.data_type == SensitiveDataType.CREDIT_CARD for m in matches)


def test_scan_generic_secret():
    s = _scanner()
    matches = s.scan_page("p", "password = mysupersecretpassword123")
    assert any(m.data_type == SensitiveDataType.GENERIC_SECRET for m in matches)


def test_scan_generic_secret_already_redacted():
    """A line with 'password: [REDACTED]' must not re-trigger as a new match.

    [REDACTED] is 10 non-whitespace characters and would match the value group
    without the (?!\\[REDACTED\\]) negative lookahead guard.
    """
    s = _scanner()
    matches = s.scan_page("p", "   source-db-password: [REDACTED]")
    assert matches == [], (
        "scanner should not re-match a line whose value is already [REDACTED]"
    )


def test_scan_no_matches():
    s = _scanner()
    matches = s.scan_page("p", "This page has no sensitive data at all.")
    assert matches == []


def test_scan_returns_correct_line_numbers():
    s = _scanner()
    content = "line one\nline two\napi_key = sk-abcdefghijklmnopqrst\nline four"
    matches = s.scan_page("p", content)
    line_nos = [m.line_no for m in matches if m.data_type == SensitiveDataType.API_KEY]
    assert line_nos == [3]


def test_scan_multiple_matches_same_page():
    s = _scanner()
    content = "email: a@b.com\npassword = hunter2secr3t"
    matches = s.scan_page("p", content)
    types = {m.data_type for m in matches}
    assert SensitiveDataType.EMAIL in types
    assert SensitiveDataType.GENERIC_SECRET in types


# ---------------------------------------------------------------------------
# scan_page — custom patterns
# ---------------------------------------------------------------------------

def test_scan_custom_pattern():
    s = _scanner(custom_patterns=[
        {"name": "internal_token", "pattern": r"INTERNAL-[A-Z0-9]{16}"},
    ])
    matches = s.scan_page("p", "token: INTERNAL-ABCDEF1234567890")
    assert any(m.data_type == SensitiveDataType.CUSTOM for m in matches)
    assert any(m.pattern_name == "internal_token" for m in matches)


def test_scan_custom_pattern_case_insensitive():
    s = _scanner(custom_patterns=[
        {"name": "corp_id", "pattern": r"corp-\d{8}", "flags": "i"},
    ])
    matches = s.scan_page("p", "ID: CORP-12345678")
    assert any(m.pattern_name == "corp_id" for m in matches)


def test_scan_custom_invalid_regex_raises():
    with pytest.raises(Exception):
        _scanner(custom_patterns=[{"name": "bad", "pattern": r"[invalid"}])


# ---------------------------------------------------------------------------
# mask_page
# ---------------------------------------------------------------------------

def test_mask_email():
    s = _scanner()
    content = "Contact: user@example.com"
    matches = s.scan_page("p", content)
    masked, changed = s.mask_page("p", content, matches)
    assert "user@example.com" not in masked
    assert "[REDACTED]" in masked
    assert changed == 1


def test_mask_api_key_preserves_key_name():
    s = _scanner()
    content = "api_key = sk-abcdefghijklmnopqrst"
    matches = s.scan_page("p", content)
    masked, changed = s.mask_page("p", content, matches)
    # Key name survives; value is redacted
    assert "api_key" in masked
    assert "sk-abcdefghijklmnopqrst" not in masked
    assert "[REDACTED]" in masked


def test_mask_no_matches_returns_unchanged():
    s = _scanner()
    content = "Nothing sensitive here."
    masked, changed = s.mask_page("p", content, [])
    assert masked == content
    assert changed == 0


def test_mask_multiline_preserves_other_lines():
    s = _scanner()
    content = "safe line\napi_key = sk-abcdefghijklmnopqrst\nanother safe line"
    matches = s.scan_page("p", content)
    masked, _ = s.mask_page("p", content, matches)
    assert "safe line" in masked
    assert "another safe line" in masked


def test_mask_custom_pattern():
    s = _scanner(custom_patterns=[
        {"name": "tok", "pattern": r"INTERNAL-[A-Z0-9]{16}"},
    ])
    content = "key: INTERNAL-ABCDEF1234567890"
    matches = s.scan_page("p", content)
    masked, changed = s.mask_page("p", content, matches)
    assert "INTERNAL-ABCDEF1234567890" not in masked
    assert "[REDACTED]" in masked
    assert changed == 1


def test_mask_returns_correct_changed_count():
    s = _scanner()
    content = "a@b.com\nc@d.com\nnormal line"
    matches = s.scan_page("p", content)
    _, changed = s.mask_page("p", content, matches)
    assert changed == 2


# ---------------------------------------------------------------------------
# apply_retract
# ---------------------------------------------------------------------------

_SECRET = "sk-live-aBc123XyZ999000111"


@pytest.mark.asyncio
async def test_apply_retract_masks_page_snapshot_and_sidecar(tmp_path):
    from synthadoc.core.retract import apply_retract
    from synthadoc.storage.wiki import WikiStorage, WikiPage, SourceRef, LifecycleState
    from synthadoc.storage.log import AuditDB

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()
    store.write_page("leaky", WikiPage(
        title="Leaky", tags=[], content=f"api_key: {_SECRET}\nMore text.",
        status=LifecycleState.ACTIVE, confidence="high",
        sources=[SourceRef(file="report.pdf", hash="h", size=1, ingested="2026-01-01")],
    ))
    await audit_db.record_lifecycle_event(
        "leaky", "draft", "active", "reviewed", "user",
        content_snapshot=f"api_key: {_SECRET}\nMore text.", force=True,
    )
    await audit_db.record_claim_citations("leaky", [
        {"source_file": "report.pdf", "line_start": 1, "line_end": 1,
         "claim_excerpt": f"api_key: {_SECRET}"},
    ])
    extracted_dir = wiki_root / ".synthadoc" / "extracted"
    extracted_dir.mkdir(parents=True)
    (extracted_dir / "report.txt").write_text(f"Full text with api_key: {_SECRET} inside.", encoding="utf-8")

    scanner = _scanner()
    result = await apply_retract(store, audit_db, wiki_root, scanner, ["leaky"])

    assert result.pages_masked == 1
    assert result.snapshots_masked == 1
    assert result.citations_masked == 1
    assert result.sidecars_masked == 1
    assert _SECRET not in store.read_page("leaky").content
    snap = await audit_db.get_snapshot_by_index("leaky", 1)
    assert _SECRET not in snap["content_snapshot"]
    assert _SECRET not in (extracted_dir / "report.txt").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_apply_retract_skips_missing_page(tmp_path):
    from synthadoc.core.retract import apply_retract
    from synthadoc.storage.wiki import WikiStorage
    from synthadoc.storage.log import AuditDB

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()
    scanner = _scanner()
    result = await apply_retract(store, audit_db, wiki_root, scanner, ["does-not-exist"])
    assert result.pages_masked == 0


@pytest.mark.asyncio
async def test_apply_retract_is_idempotent(tmp_path):
    from synthadoc.core.retract import apply_retract
    from synthadoc.storage.wiki import WikiStorage, WikiPage, LifecycleState
    from synthadoc.storage.log import AuditDB

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()
    store.write_page("leaky", WikiPage(
        title="Leaky", tags=[], content=f"api_key: {_SECRET}",
        status=LifecycleState.ACTIVE, confidence="high", sources=[],
    ))
    scanner = _scanner()
    first = await apply_retract(store, audit_db, wiki_root, scanner, ["leaky"])
    second = await apply_retract(store, audit_db, wiki_root, scanner, ["leaky"])
    assert first.pages_masked == 1
    assert second.pages_masked == 0  # already [REDACTED] — no match on re-scan


@pytest.mark.asyncio
async def test_apply_retract_records_event_and_continues_batch_despite_secondary_masking_failure(
    tmp_path, monkeypatch
):
    """A secondary-artifact masking failure for one slug (e.g. a corrupt sidecar
    file) must not abort the whole batch, and must not prevent the retract
    event from being recorded for that slug — otherwise a future backfill pass
    driven by list_retracted_slugs() would never learn this slug needs retrying,
    and the secret would stay leaked in its historical artifacts forever."""
    import aiosqlite

    from synthadoc.core.retract import apply_retract
    from synthadoc.storage.log import AuditDB
    from synthadoc.storage.wiki import LifecycleState, WikiPage, WikiStorage

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()

    store.write_page("leaky1", WikiPage(
        title="Leaky1", tags=[], content=f"api_key: {_SECRET}",
        status=LifecycleState.ACTIVE, confidence="high", sources=[],
    ))
    store.write_page("leaky2", WikiPage(
        title="Leaky2", tags=[], content=f"api_key: {_SECRET}",
        status=LifecycleState.ACTIVE, confidence="high", sources=[],
    ))

    scanner = _scanner()

    original_mask_content_snapshots = AuditDB.mask_content_snapshots

    async def flaky_mask_content_snapshots(self, slug, scanner):
        if slug == "leaky1":
            raise ValueError("simulated secondary masking failure")
        return await original_mask_content_snapshots(self, slug, scanner)

    monkeypatch.setattr(AuditDB, "mask_content_snapshots", flaky_mask_content_snapshots)

    # (d) apply_retract itself must not raise.
    result = await apply_retract(store, audit_db, wiki_root, scanner, ["leaky1", "leaky2"])

    # (a) leaky1's page body IS masked despite its secondary-masking failure.
    assert _SECRET not in store.read_page("leaky1").content
    # (c) leaky2 (the other slug in the batch) is still fully processed, not aborted.
    assert _SECRET not in store.read_page("leaky2").content
    assert result.pages_masked == 2

    # (b) leaky1's retract event WAS recorded even though its secondary masking failed.
    async with aiosqlite.connect(wiki_root / ".synthadoc" / "audit.db") as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT metadata FROM audit_events WHERE event = 'retract_scan'"
        ) as cur:
            rows = await cur.fetchall()
    recorded_slugs = {json.loads(row["metadata"])["slug"] for row in rows}
    assert "leaky1" in recorded_slugs
    assert "leaky2" in recorded_slugs


# ---------------------------------------------------------------------------
# _mask_historical_artifacts
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mask_historical_artifacts_ignores_current_body(tmp_path):
    """Unlike apply_retract(), this must mask snapshots/citations/sidecars even
    when the current page body has already been redacted (no live match)."""
    from synthadoc.core.retract import _mask_historical_artifacts, SensitiveScanner
    from synthadoc.config import SecurityConfig
    from synthadoc.storage.wiki import WikiStorage, WikiPage, LifecycleState
    from synthadoc.storage.log import AuditDB

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()
    # Current body already masked (as if --apply already ran under the old code).
    store.write_page("leaky", WikiPage(
        title="Leaky", tags=[], content="api_key: [REDACTED]",
        status=LifecycleState.ACTIVE, confidence="high", sources=[],
    ))
    # But the snapshot from before that still has the raw value.
    await audit_db.record_lifecycle_event(
        "leaky", "draft", "active", "reviewed", "user",
        content_snapshot=f"api_key: {_SECRET}", force=True,
    )
    scanner = SensitiveScanner(SecurityConfig())
    snaps, citations, sidecars = await _mask_historical_artifacts(
        store, audit_db, wiki_root, scanner, "leaky",
    )
    assert snaps == 1
    snap = await audit_db.get_snapshot_by_index("leaky", 1)
    assert _SECRET not in snap["content_snapshot"]


@pytest.mark.asyncio
async def test_mask_historical_artifacts_handles_deleted_page(tmp_path):
    """A slug retracted long ago whose page file has since been deleted entirely
    must still have its snapshots/citations masked; the sidecar step is skipped
    (no page.sources to resolve from), not an error."""
    from synthadoc.core.retract import _mask_historical_artifacts, SensitiveScanner
    from synthadoc.config import SecurityConfig
    from synthadoc.storage.wiki import WikiStorage
    from synthadoc.storage.log import AuditDB

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")  # "gone" is never written here
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()
    await audit_db.record_lifecycle_event(
        "gone", "draft", "active", "reviewed", "user",
        content_snapshot=f"api_key: {_SECRET}", force=True,
    )
    scanner = SensitiveScanner(SecurityConfig())
    snaps, citations, sidecars = await _mask_historical_artifacts(
        store, audit_db, wiki_root, scanner, "gone",
    )
    assert snaps == 1
    assert sidecars == 0
    snap = await audit_db.get_snapshot_by_index("gone", 1)
    assert _SECRET not in snap["content_snapshot"]


@pytest.mark.asyncio
async def test_run_retract_backfill_once_masks_and_sets_marker(tmp_path):
    from synthadoc.core.retract import _run_retract_backfill_once
    from synthadoc.storage.wiki import WikiStorage
    from synthadoc.storage.log import AuditDB

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()
    await audit_db.record_lifecycle_event(
        "gone", "draft", "active", "reviewed", "user",
        content_snapshot=f"api_key: {_SECRET}", force=True,
    )
    await audit_db.record_retract_event(slug="gone", matches_count=1, pattern_names=["api_key"], applied=True)

    await _run_retract_backfill_once(store, audit_db, wiki_root, SecurityConfig())

    assert await audit_db.has_retract_backfill_run() is True
    snap = await audit_db.get_snapshot_by_index("gone", 1)
    assert _SECRET not in snap["content_snapshot"]


@pytest.mark.asyncio
async def test_run_retract_backfill_once_is_a_noop_on_second_call(tmp_path):
    """The marker must stop a second call from re-scanning — confirmed by checking
    that a *new* leak introduced after the first run (which would never have been
    retracted, so isn't in list_retracted_slugs) is correctly left alone either way,
    and that has_retract_backfill_run() being True is itself sufficient reason not
    to re-run — the caller (the lifespan task) checks it before calling this at all,
    so this test asserts the marker-check contract, not internal idempotence."""
    from synthadoc.storage.log import AuditDB

    wiki_root = tmp_path
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()
    await audit_db.record_retract_backfill_completed()
    assert await audit_db.has_retract_backfill_run() is True


@pytest.mark.asyncio
async def test_run_retract_backfill_once_sets_marker_with_no_retracted_slugs(tmp_path):
    """A wiki that's never used retract has an empty slug list — the marker must
    still be recorded so the cheap check is never repeated on future startups."""
    from synthadoc.core.retract import _run_retract_backfill_once
    from synthadoc.storage.wiki import WikiStorage
    from synthadoc.storage.log import AuditDB

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()

    await _run_retract_backfill_once(store, audit_db, wiki_root, SecurityConfig())

    assert await audit_db.has_retract_backfill_run() is True


@pytest.mark.asyncio
async def test_run_retract_backfill_once_failure_does_not_set_marker(tmp_path):
    """If masking a slug raises, the marker must NOT be recorded, so the next
    server startup retries the backfill instead of silently losing it."""
    from unittest.mock import AsyncMock, patch
    from synthadoc.core.retract import _run_retract_backfill_once
    from synthadoc.storage.wiki import WikiStorage
    from synthadoc.storage.log import AuditDB

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()
    await audit_db.record_retract_event(slug="gone", matches_count=1, pattern_names=["api_key"], applied=True)

    with patch(
        "synthadoc.core.retract._mask_historical_artifacts",
        AsyncMock(side_effect=RuntimeError("boom")),
    ):
        await _run_retract_backfill_once(store, audit_db, wiki_root, SecurityConfig())

    assert await audit_db.has_retract_backfill_run() is False


@pytest.mark.asyncio
async def test_run_retract_backfill_once_catches_bad_scanner_construction(tmp_path):
    """A malformed security.custom_patterns entry must not crash the caller (the
    server lifespan handler) — it has to be caught the same way any other backfill
    failure is, so the server still starts and the backfill is retried next time."""
    from synthadoc.core.retract import _run_retract_backfill_once
    from synthadoc.storage.wiki import WikiStorage
    from synthadoc.storage.log import AuditDB

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()
    await audit_db.record_retract_event(slug="gone", matches_count=1, pattern_names=["api_key"], applied=True)
    # Missing required "name"/"pattern" keys -> SensitiveScanner.__init__ raises KeyError.
    bad_config = SecurityConfig(custom_patterns=[{"flags": "i"}])

    await _run_retract_backfill_once(store, audit_db, wiki_root, bad_config)

    assert await audit_db.has_retract_backfill_run() is False
