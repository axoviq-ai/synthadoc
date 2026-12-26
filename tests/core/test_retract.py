# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
from __future__ import annotations

import json

import pytest
from synthadoc.config import SecurityConfig
from synthadoc.core.retract import SensitiveDataType, ScanMatch, SensitiveScanner
from synthadoc.core.source_names import with_url_suffix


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


@pytest.mark.asyncio
async def test_apply_retract_masks_secret_only_in_frontmatter_resource(tmp_path):
    """A secret that appears only in the frontmatter (here the ``resource`` source
    URL), never in the body, must still be found and masked — read_page() strips
    the frontmatter off ``page.content``, so masking only the body would miss it."""
    from synthadoc.core.retract import apply_retract
    from synthadoc.storage.log import AuditDB
    from synthadoc.storage.wiki import LifecycleState, WikiPage, WikiStorage

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()
    store.write_page("leaky", WikiPage(
        title="Leaky", tags=[], content="Nothing sensitive in the body.",
        status=LifecycleState.ACTIVE, confidence="high", sources=[],
        resource=f"https://example.com/doc?api_key={_SECRET}",
    ))
    assert _SECRET in store.read_raw_text("leaky")

    result = await apply_retract(store, audit_db, wiki_root, _scanner(), ["leaky"])

    assert result.pages_masked == 1
    raw = (wiki_root / "wiki" / "leaky.md").read_text(encoding="utf-8")
    assert _SECRET not in raw
    page = store.read_page("leaky")
    assert isinstance(page.resource, str)
    assert "[REDACTED]" in page.resource
    assert page.title == "Leaky"
    assert page.content.strip() == "Nothing sensitive in the body."


@pytest.mark.asyncio
async def test_apply_retract_masks_secret_in_frontmatter_lint_warning_claim(tmp_path):
    """A secret quoted in a ``lint_warnings[].claim`` frontmatter entry must be masked,
    and the YAML must still parse afterward."""
    from synthadoc.core.retract import apply_retract
    from synthadoc.storage.log import AuditDB
    from synthadoc.storage.wiki import LifecycleState, WikiPage, WikiStorage

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()
    store.write_page("leaky", WikiPage(
        title="Leaky", tags=[], content="Clean body.",
        status=LifecycleState.ACTIVE, confidence="high", sources=[],
        lint_warnings=[{"claim": f"api_key: {_SECRET}", "reason": "unsupported"}],
    ))

    result = await apply_retract(store, audit_db, wiki_root, _scanner(), ["leaky"])

    assert result.pages_masked == 1
    assert _SECRET not in store.read_raw_text("leaky")
    page = store.read_page("leaky")
    assert len(page.lint_warnings) == 1
    assert _SECRET not in page.lint_warnings[0]["claim"]
    assert "[REDACTED]" in page.lint_warnings[0]["claim"]
    assert page.lint_warnings[0]["reason"] == "unsupported"


@pytest.mark.asyncio
async def test_apply_retract_preserves_unmodeled_frontmatter_keys(tmp_path):
    """Masking rewrites only the matched substrings, so a frontmatter key the
    WikiPage dataclass doesn't model (e.g. a user-added Obsidian property) and
    every unmatched line must survive byte-for-byte."""
    from synthadoc.core.retract import apply_retract
    from synthadoc.storage.log import AuditDB
    from synthadoc.storage.wiki import WikiStorage

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()
    original = (
        "---\n"
        "title: Leaky\n"
        "my_custom_property: keep me\n"
        "status: active\n"
        "---\n\n"
        f"api_key: {_SECRET}\n"
        "Other line.\n"
    )
    (wiki_root / "wiki" / "leaky.md").write_text(original, encoding="utf-8")

    await apply_retract(store, audit_db, wiki_root, _scanner(), ["leaky"])

    raw = store.read_raw_text("leaky")
    assert raw == original.replace(_SECRET, "[REDACTED]")


# A source filename whose 9-digit run coincidentally matches the SSN pattern
# (area 123, group 45, serial 6789 — none of the regex's excluded values).
_SSN_LIKE_SOURCE = "raw_sources/invoice-123456789.pdf"


@pytest.mark.asyncio
async def test_apply_retract_masks_sidecar_when_mask_corrupts_sources_file(tmp_path):
    """When the raw-text mask rewrites a ``sources[].file`` frontmatter value
    (here an SSN-like digit run in the filename), the sidecar step must still
    resolve the sidecar from the PRE-mask source path. Otherwise it would look
    for ``invoice-[REDACTED].txt``, find nothing, and leave the real secret in
    the real sidecar forever."""
    from synthadoc.core.retract import apply_retract
    from synthadoc.storage.log import AuditDB
    from synthadoc.storage.wiki import LifecycleState, SourceRef, WikiPage, WikiStorage

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()
    store.write_page("invoice", WikiPage(
        title="Invoice", tags=[], content=f"api_key: {_SECRET}\nMore text.",
        status=LifecycleState.ACTIVE, confidence="high",
        sources=[SourceRef(file=_SSN_LIKE_SOURCE, hash="h", size=1, ingested="2026-01-01")],
    ))
    assert _SSN_LIKE_SOURCE in store.read_raw_text("invoice")
    extracted_dir = wiki_root / ".synthadoc" / "extracted"
    extracted_dir.mkdir(parents=True)
    sidecar = extracted_dir / "invoice-123456789.txt"
    sidecar.write_text(f"Full text with api_key: {_SECRET} inside.", encoding="utf-8")

    result = await apply_retract(store, audit_db, wiki_root, _scanner(), ["invoice"])

    assert result.pages_masked == 1
    # The frontmatter sources[].file value was itself scanned and masked.
    page = store.read_page("invoice")
    assert page.sources[0].file == "raw_sources/invoice-[REDACTED].pdf"
    # Regression: the sidecar was resolved from the pre-mask path and masked.
    assert result.sidecars_masked == 1
    assert _SECRET not in sidecar.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_backfill_slugs_derives_sources_from_current_page(tmp_path):
    """Backfill callers never rewrite the page, so _mask_historical_artifacts()
    called without ``sources`` must still derive them via read_page() and mask
    the sidecar — and must leave the page file itself untouched."""
    from synthadoc.core.retract import _backfill_slugs, _mask_historical_artifacts
    from synthadoc.storage.log import AuditDB
    from synthadoc.storage.wiki import LifecycleState, SourceRef, WikiPage, WikiStorage

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()
    store.write_page("invoice", WikiPage(
        title="Invoice", tags=[], content="api_key: [REDACTED]",
        status=LifecycleState.ACTIVE, confidence="high",
        sources=[SourceRef(file=_SSN_LIKE_SOURCE, hash="h", size=1, ingested="2026-01-01")],
    ))
    raw_before = store.read_raw_text("invoice")
    extracted_dir = wiki_root / ".synthadoc" / "extracted"
    extracted_dir.mkdir(parents=True)
    sidecar = extracted_dir / "invoice-123456789.txt"
    sidecar.write_text(f"Full text with api_key: {_SECRET} inside.", encoding="utf-8")

    snaps, cites, sidecars, failed = await _backfill_slugs(
        store, audit_db, wiki_root, _scanner(), ["invoice"],
    )

    assert (snaps, cites, sidecars, failed) == (0, 0, 1, 0)
    assert _SECRET not in sidecar.read_text(encoding="utf-8")
    assert store.read_raw_text("invoice") == raw_before

    # Direct call without ``sources`` on a now-clean sidecar: same derivation path,
    # nothing left to mask.
    assert await _mask_historical_artifacts(
        store, audit_db, wiki_root, _scanner(), "invoice",
    ) == (0, 0, 0)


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
async def test_backfill_slugs_isolates_per_slug_failure(tmp_path):
    """One slug raising must not stop the others: the failing slug is counted in
    failed_count, the succeeding slug's counts are returned, nothing propagates."""
    from unittest.mock import AsyncMock, patch
    from synthadoc.core.retract import _backfill_slugs
    from synthadoc.storage.wiki import WikiStorage

    async def _fake_mask(store, audit_db, wiki_root_arg, scanner, slug):
        if slug == "bad":
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        return (1, 2, 3)

    with patch(
        "synthadoc.core.retract._mask_historical_artifacts",
        AsyncMock(side_effect=_fake_mask),
    ) as mock_mask:
        totals = await _backfill_slugs(
            WikiStorage(tmp_path / "wiki"), object(), tmp_path, _scanner(),
            ["bad", "good"],
        )

    assert totals == (1, 2, 3, 1)
    assert [c.args[4] for c in mock_mask.await_args_list] == ["bad", "good"]


@pytest.mark.asyncio
async def test_run_retract_backfill_once_per_slug_failure_still_sets_marker(tmp_path):
    """A slug whose masking fails (often deterministically, e.g. a non-UTF-8
    sidecar) must be skipped, the other slugs still processed, and the marker
    still recorded — otherwise every future server restart would hit the same
    slug, fail the same way, and the automatic backfill would never complete.
    Recovery for the failed slug is a manual 'synthadoc retract backfill' re-run."""
    from synthadoc.core.retract import _mask_historical_artifacts as real_mask
    from synthadoc.core.retract import _run_retract_backfill_once
    from synthadoc.storage.wiki import WikiStorage
    from synthadoc.storage.log import AuditDB
    from unittest.mock import AsyncMock, patch

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()
    for slug in ("bad", "good"):
        await audit_db.record_lifecycle_event(
            slug, "draft", "active", "reviewed", "user",
            content_snapshot=f"api_key: {_SECRET}", force=True,
        )
        await audit_db.record_retract_event(
            slug=slug, matches_count=1, pattern_names=["api_key"], applied=True,
        )

    async def _flaky(store_arg, audit_arg, root_arg, scanner, slug):
        if slug == "bad":
            raise RuntimeError("boom")
        return await real_mask(store_arg, audit_arg, root_arg, scanner, slug)

    with patch(
        "synthadoc.core.retract._mask_historical_artifacts",
        AsyncMock(side_effect=_flaky),
    ):
        await _run_retract_backfill_once(store, audit_db, wiki_root, SecurityConfig())

    assert await audit_db.has_retract_backfill_run() is True
    good_snap = await audit_db.get_snapshot_by_index("good", 1)
    assert _SECRET not in good_snap["content_snapshot"]
    bad_snap = await audit_db.get_snapshot_by_index("bad", 1)
    assert _SECRET in bad_snap["content_snapshot"]  # skipped, left for a manual re-run


@pytest.mark.asyncio
async def test_run_retract_backfill_once_outer_failure_does_not_set_marker(tmp_path):
    """A failure outside the per-slug loop (here, listing the retracted slugs)
    must NOT record the marker, so the next server startup retries."""
    from unittest.mock import AsyncMock, patch
    from synthadoc.core.retract import _run_retract_backfill_once
    from synthadoc.storage.wiki import WikiStorage
    from synthadoc.storage.log import AuditDB

    wiki_root = tmp_path
    store = WikiStorage(wiki_root / "wiki")
    audit_db = AuditDB(wiki_root / ".synthadoc" / "audit.db")
    await audit_db.init()

    with patch.object(
        audit_db, "list_retracted_slugs", AsyncMock(side_effect=RuntimeError("db down")),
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


# ---------------------------------------------------------------------------
# apply_retract_candidates: staged pages under wiki/candidates/
# ---------------------------------------------------------------------------

def _staged(tmp_path, slug, text):
    cand = tmp_path / "wiki" / "candidates"
    cand.mkdir(parents=True, exist_ok=True)
    (cand / f"{slug}.md").write_text(text, encoding="utf-8")
    return cand / f"{slug}.md"


@pytest.mark.asyncio
async def test_apply_retract_candidates_masks_staged_page_and_sidecar(tmp_path):
    from synthadoc.core.retract import apply_retract_candidates
    from synthadoc.storage.log import AuditDB

    audit_db = AuditDB(tmp_path / ".synthadoc" / "audit.db")
    await audit_db.init()
    path = _staged(tmp_path, "staged",
                   "---\nstatus: candidate\nsources:\n- file: report.pdf\n  hash: h\n"
                   f"  size: 1\n  ingested: '2026-01-01'\n---\n# Staged\n\napi_key: {_SECRET}\n")
    extracted = tmp_path / ".synthadoc" / "extracted"
    extracted.mkdir(parents=True)
    (extracted / "report.txt").write_text(f"text api_key: {_SECRET}", encoding="utf-8")

    result = await apply_retract_candidates(audit_db, tmp_path, _scanner(), ["staged"])

    assert result.pages_masked == 1
    assert result.sidecars_masked == 1
    assert _SECRET not in path.read_text(encoding="utf-8")
    assert "status: candidate" in path.read_text(encoding="utf-8")
    assert _SECRET not in (extracted / "report.txt").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_apply_retract_candidates_leaves_live_page_alone(tmp_path):
    """A staged page and a live page can share a slug; only the staged copy is touched."""
    from synthadoc.core.retract import apply_retract_candidates
    from synthadoc.storage.log import AuditDB

    audit_db = AuditDB(tmp_path / ".synthadoc" / "audit.db")
    await audit_db.init()
    live = tmp_path / "wiki" / "same.md"
    live.parent.mkdir(parents=True)
    live.write_text(f"# Live\n\napi_key: {_SECRET}\n", encoding="utf-8")
    _staged(tmp_path, "same", f"# Staged\n\napi_key: {_SECRET}\n")

    await apply_retract_candidates(audit_db, tmp_path, _scanner(), ["same"])

    assert _SECRET in live.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_apply_retract_candidates_missing_clean_and_idempotent(tmp_path):
    from synthadoc.core.retract import apply_retract_candidates
    from synthadoc.storage.log import AuditDB

    audit_db = AuditDB(tmp_path / ".synthadoc" / "audit.db")
    await audit_db.init()
    _staged(tmp_path, "clean", "# Clean\n\nNothing here.\n")
    _staged(tmp_path, "leaky", f"# Leaky\n\napi_key: {_SECRET}\n")
    scanner = _scanner()

    first = await apply_retract_candidates(audit_db, tmp_path, scanner, ["clean", "gone", "leaky"])
    second = await apply_retract_candidates(audit_db, tmp_path, scanner, ["clean", "gone", "leaky"])

    assert first.pages_masked == 1
    assert second.pages_masked == 0


@pytest.mark.asyncio
async def test_apply_retract_candidates_refuses_path_slugs(tmp_path):
    from synthadoc.core.retract import apply_retract_candidates
    from synthadoc.storage.log import AuditDB

    audit_db = AuditDB(tmp_path / ".synthadoc" / "audit.db")
    await audit_db.init()
    outside = tmp_path / "wiki" / "outside.md"
    outside.parent.mkdir(parents=True)
    outside.write_text(f"api_key: {_SECRET}\n", encoding="utf-8")
    _staged(tmp_path, "x", "# x\n")

    result = await apply_retract_candidates(audit_db, tmp_path, _scanner(), ["../outside"])

    assert result.pages_masked == 0
    assert _SECRET in outside.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_apply_retract_candidates_masks_held_source_text(tmp_path):
    """A refresh holds the new source text until review; it is scanned like any sidecar,
    even when the candidate body itself is clean."""
    from synthadoc.core import pending_sources
    from synthadoc.core.retract import apply_retract_candidates
    from synthadoc.storage.log import AuditDB

    audit_db = AuditDB(tmp_path / ".synthadoc" / "audit.db")
    await audit_db.init()
    _staged(tmp_path, "held", "# Held\n\nNothing here.\n")
    pending_sources.hold(tmp_path, "held", "rates-savings", f"text api_key: {_SECRET}", [])

    result = await apply_retract_candidates(audit_db, tmp_path, _scanner(), ["held"])

    text = tmp_path / ".synthadoc" / "extracted" / "pending" / "held" / "rates-savings.txt"
    assert _SECRET not in text.read_text(encoding="utf-8")
    assert result.sidecars_masked == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("source,saved,body", [
    ("https://bank.example/rates/savings", "rates-savings", ""),
    ("https://bank.example/rates/savings", with_url_suffix("rates-savings", "https://bank.example/rates/savings"), ""),
    ("https://bank.example/savings", "savings", ""),
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "youtube-dqw4w9wgxcq", ""),
    ("https://bank.example/a/" + "x" * 90, "a-" + "x" * 78, ""),
    ("https://bank.example/rates/savings", "named-by-the-skill", " ^[named-by-the-skill:1-1]"),
])
async def test_apply_retract_masks_saved_text_of_url_sources(tmp_path, source, saved, body):
    from synthadoc.core.retract import apply_retract
    from synthadoc.storage.log import AuditDB
    from synthadoc.storage.wiki import LifecycleState, SourceRef, WikiPage, WikiStorage

    store = WikiStorage(tmp_path / "wiki")
    audit_db = AuditDB(tmp_path / ".synthadoc" / "audit.db")
    await audit_db.init()
    store.write_page("leaky", WikiPage(
        title="Leaky", tags=[], content=f"api_key: {_SECRET}{body}",
        status=LifecycleState.ACTIVE, confidence="high",
        sources=[SourceRef(file=source, hash="h", size=1, ingested="2026-01-01")],
    ))
    text = tmp_path / ".synthadoc" / "extracted" / f"{saved}.txt"
    text.parent.mkdir(parents=True)
    text.write_text(f"api_key: {_SECRET}", encoding="utf-8")

    result = await apply_retract(store, audit_db, tmp_path, _scanner(), ["leaky"])

    assert result.sidecars_masked == 1
    assert _SECRET not in text.read_text(encoding="utf-8")
