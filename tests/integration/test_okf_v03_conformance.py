# SPDX-License-Identifier: AGPL-3.0-or-later
import json
import subprocess
import sys
from pathlib import Path

import pytest

from synthadoc.core.export import ExportAgent, ExportOptions
from synthadoc.storage.wiki import WikiStorage, WikiPage, LifecycleState

_VENDOR_DIR = Path(__file__).resolve().parents[1] / "vendor" / "okf"


def _write_bundle(root: Path, manifest: dict[str, str]) -> None:
    for rel_path, content in manifest.items():
        dest = root / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8", newline="\n")


def _run_vendor_script(script: str, bundle_dir: Path, *extra_args: str) -> dict:
    proc = subprocess.run(
        [sys.executable, str(_VENDOR_DIR / script), str(bundle_dir), "--json", *extra_args],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.asyncio
async def test_exported_bundle_validates_clean(tmp_path):
    store = WikiStorage(tmp_path / "wiki")
    store.write_page("alan-turing", WikiPage(
        title="Alan Turing", tags=["mathematics"], content="Father of computer science.",
        status=LifecycleState.ACTIVE, confidence="high", sources=[],
        created="2026-05-01", type="person",
    ))
    agent = ExportAgent(
        store=store, wiki_root=tmp_path, wiki_name="test-wiki",
        audit_db_path=tmp_path / ".synthadoc" / "audit.db",
        routing_path=tmp_path / "ROUTING.md",
    )
    manifest = await agent.run(ExportOptions(format="okf"))
    bundle_dir = tmp_path / "bundle"
    _write_bundle(bundle_dir, manifest)

    data = _run_vendor_script("validate.py", bundle_dir)
    assert data["errors"] == 0, data["findings"]


@pytest.mark.asyncio
async def test_exported_bundle_scan_finds_all_concepts(tmp_path):
    store = WikiStorage(tmp_path / "wiki")
    store.write_page("alan-turing", WikiPage(
        title="Alan Turing", tags=[], content="Father of computer science.",
        status=LifecycleState.ACTIVE, confidence="high", sources=[],
        created="2026-05-01", type="person",
    ))
    store.write_page("grace-hopper", WikiPage(
        title="Grace Hopper", tags=[], content="Compiler pioneer.",
        status=LifecycleState.ACTIVE, confidence="high", sources=[],
        created="2026-05-01", type="person",
    ))
    agent = ExportAgent(
        store=store, wiki_root=tmp_path, wiki_name="test-wiki",
        audit_db_path=tmp_path / ".synthadoc" / "audit.db",
        routing_path=tmp_path / "ROUTING.md",
    )
    manifest = await agent.run(ExportOptions(format="okf"))
    bundle_dir = tmp_path / "bundle"
    _write_bundle(bundle_dir, manifest)

    data = _run_vendor_script("scan.py", bundle_dir)
    assert data["summary"]["concepts"] == 2


@pytest.mark.asyncio
async def test_empty_bundle_validates_clean(tmp_path):
    """A wiki with zero pages must still produce a conformant bundle (index.md only)."""
    store = WikiStorage(tmp_path / "wiki")
    agent = ExportAgent(
        store=store, wiki_root=tmp_path, wiki_name="empty-wiki",
        audit_db_path=tmp_path / ".synthadoc" / "audit.db",
        routing_path=tmp_path / "ROUTING.md",
    )
    manifest = await agent.run(ExportOptions(format="okf"))
    bundle_dir = tmp_path / "bundle"
    _write_bundle(bundle_dir, manifest)

    data = _run_vendor_script("validate.py", bundle_dir)
    assert data["errors"] == 0, data["findings"]
