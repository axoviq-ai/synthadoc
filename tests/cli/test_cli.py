# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
import pytest
from typer.testing import CliRunner
from synthadoc.cli.main import app

runner = CliRunner()


def test_version():
    from synthadoc import __version__
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_no_args_shows_help():
    """Bare `synthadoc` must print usage, not silently exit."""
    result = runner.invoke(app, [])
    assert result.exit_code == 0
    assert "Usage" in result.output
    assert "synthadoc" in result.output.lower()


# ---------------------------------------------------------------------------
# install
# ---------------------------------------------------------------------------

def test_install_creates_fresh_wiki(tmp_path, monkeypatch):
    """install creates wiki structure and registers the path."""
    import synthadoc.cli.install as install_mod
    import synthadoc.cli.plugin as plugin_mod
    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    monkeypatch.setattr(install_mod, "_assign_wiki_port", lambda reserved, start=7070: 7070)
    monkeypatch.setattr(plugin_mod, "_install_dataview", lambda wiki_path: "skipped")

    result = runner.invoke(app, ["install", "my-wiki", "--target", str(tmp_path)])
    assert result.exit_code == 0, result.output

    dest = tmp_path / "my-wiki"
    assert (dest / "AGENTS.md").exists()
    assert (dest / "log.md").exists()
    assert (dest / "wiki" / "index.md").exists()
    assert (dest / ".synthadoc" / "config.toml").exists()

    registry = install_mod._read_registry()
    assert "my-wiki" in registry
    assert registry["my-wiki"]["path"] == str(dest.resolve())
    assert registry["my-wiki"]["demo"] is None


def test_install_demo_copies_template(tmp_path, monkeypatch):
    """install --demo copies the demo template and flags it in the registry."""
    import synthadoc.cli.install as install_mod
    import synthadoc.cli.plugin as plugin_mod
    source = tmp_path / "tpl"
    source.mkdir()
    (source / "wiki").mkdir()
    (source / "wiki" / "index.md").write_text("# Index")
    monkeypatch.setattr(install_mod, "_DEMOS", {"my-demo": source})
    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    monkeypatch.setattr(install_mod, "_assign_wiki_port", lambda reserved, start=7070: 7070)
    monkeypatch.setattr(plugin_mod, "_install_dataview", lambda wiki_path: "skipped")

    result = runner.invoke(app, ["install", "my-demo", "--target", str(tmp_path), "--demo"])
    assert result.exit_code == 0, result.output

    dest = tmp_path / "my-demo"
    assert (dest / "wiki" / "index.md").exists()
    registry = install_mod._read_registry()
    assert registry["my-demo"]["demo"] == "my-demo"


def test_install_fails_if_already_registered(tmp_path, monkeypatch):
    """install shows reinstall instructions when wiki is already in the registry."""
    import synthadoc.cli.install as install_mod
    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    dest = tmp_path / "my-wiki"
    dest.mkdir()
    install_mod._write_registry({"my-wiki": {"path": str(dest), "demo": None, "installed": "2026-04-09"}})

    result = runner.invoke(app, ["install", "my-wiki", "--target", str(tmp_path)])
    assert result.exit_code != 0
    assert "already installed" in result.output
    assert "uninstall" in result.output


def test_install_fails_if_dest_exists_untracked(tmp_path, monkeypatch):
    """install explains manual removal when directory exists but is not in registry."""
    import synthadoc.cli.install as install_mod
    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    (tmp_path / "existing").mkdir()

    result = runner.invoke(app, ["install", "existing", "--target", str(tmp_path)])
    assert result.exit_code != 0
    assert "not tracked" in result.output
    assert "Remove-Item" in result.output or "rm -rf" in result.output


def test_install_unknown_demo_exits_nonzero(tmp_path, monkeypatch):
    """install --demo with an unknown name exits non-zero."""
    import synthadoc.cli.install as install_mod
    monkeypatch.setattr(install_mod, "_DEMOS", {})
    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")

    result = runner.invoke(app, ["install", "no-such-demo", "--target", str(tmp_path), "--demo"])
    assert result.exit_code != 0


def test_install_output_instructs_parent_dir(tmp_path, monkeypatch):
    """install output must confirm installation and show the serve command."""
    import synthadoc.cli.install as install_mod
    import synthadoc.cli.plugin as plugin_mod
    monkeypatch.setattr(plugin_mod, "_install_dataview", lambda wiki_path: "skipped")
    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    monkeypatch.setattr(install_mod, "_assign_wiki_port", lambda reserved, start=7070: 7070)

    result = runner.invoke(app, ["install", "my-research", "--target", str(tmp_path)])
    # No absolute paths in output
    assert str(tmp_path) not in result.output
    # Must confirm installation by name
    assert "my-research" in result.output
    # use + serve commands appear in Next Steps
    assert "synthadoc use my-research" in result.output
    assert "synthadoc serve" in result.output


# ---------------------------------------------------------------------------
# uninstall
# ---------------------------------------------------------------------------

def test_uninstall_removes_wiki_after_double_confirm(tmp_path, monkeypatch):
    """uninstall deletes wiki and registry entry after both confirmations."""
    import synthadoc.cli.install as install_mod
    dest = tmp_path / "my-wiki"
    dest.mkdir()
    (dest / "wiki").mkdir()
    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    install_mod._write_registry({"my-wiki": {"path": str(dest), "demo": None, "installed": "2026-04-09"}})

    # CliRunner input: first prompt "y", second prompt the wiki name
    result = runner.invoke(app, ["uninstall", "my-wiki"], input="y\nmy-wiki\n")
    assert result.exit_code == 0, result.output
    assert not dest.exists()
    assert "my-wiki" not in install_mod._read_registry()


def test_uninstall_aborts_on_wrong_name(tmp_path, monkeypatch):
    """uninstall aborts without deleting when typed name doesn't match."""
    import synthadoc.cli.install as install_mod
    dest = tmp_path / "my-wiki"
    dest.mkdir()
    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    install_mod._write_registry({"my-wiki": {"path": str(dest), "demo": None, "installed": "2026-04-09"}})

    result = runner.invoke(app, ["uninstall", "my-wiki"], input="y\nwrong-name\n")
    assert result.exit_code != 0
    assert dest.exists()


def test_uninstall_not_registered_shows_manual_instructions(tmp_path, monkeypatch):
    """uninstall of unregistered wiki with no folder found prints manual-deletion hint."""
    import synthadoc.cli.install as install_mod
    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    # Ensure the default-location scan returns nothing so the error path fires.
    monkeypatch.setattr(install_mod, "_find_wiki_at_default_location", lambda n: None)

    result = runner.invoke(app, ["uninstall", "ghost-wiki"])
    assert result.exit_code != 0
    assert "rm -rf" in result.output or "Remove-Item" in result.output


def test_uninstall_docker_wiki_not_in_registry_found_at_default_location(tmp_path, monkeypatch):
    """uninstall finds a Docker-installed wiki at ~/wikis/<name> and deletes it after confirmation."""
    import synthadoc.cli.install as install_mod

    wiki_folder = tmp_path / "my-wiki"
    wiki_folder.mkdir()
    (wiki_folder / ".synthadoc").mkdir()
    (wiki_folder / ".synthadoc" / "config.toml").write_text("")

    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    # Registry is empty — simulates Docker-only install.
    install_mod._write_registry({})
    monkeypatch.setattr(install_mod, "_find_wiki_at_default_location", lambda n: wiki_folder if n == "my-wiki" else None)

    result = runner.invoke(app, ["uninstall", "my-wiki"], input="y\nmy-wiki\n")
    assert result.exit_code == 0, result.output
    assert not wiki_folder.exists()
    assert "not registered" in result.output.lower() or "docker" in result.output.lower()


def test_uninstall_stale_registry_path_found_at_default_location(tmp_path, monkeypatch):
    """uninstall with a stale registry path falls back to ~/wikis/<name> and deletes it."""
    import synthadoc.cli.install as install_mod

    stale_path = tmp_path / "container-path"  # doesn't exist on host
    actual_wiki = tmp_path / "actual-wiki"
    actual_wiki.mkdir()
    (actual_wiki / ".synthadoc").mkdir()
    (actual_wiki / ".synthadoc" / "config.toml").write_text("")

    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    install_mod._write_registry({"my-wiki": {"path": str(stale_path), "installed": "2026-01-01"}})
    monkeypatch.setattr(install_mod, "_find_wiki_at_default_location", lambda n: actual_wiki if n == "my-wiki" else None)

    result = runner.invoke(app, ["uninstall", "my-wiki"], input="y\nmy-wiki\n")
    assert result.exit_code == 0, result.output
    assert not actual_wiki.exists()
    assert "my-wiki" not in install_mod._read_registry()


# ---------------------------------------------------------------------------
# resolve_wiki_path
# ---------------------------------------------------------------------------

def test_resolve_wiki_path_uses_registry(tmp_path, monkeypatch):
    """A registered wiki name resolves to its recorded path, not a relative dir."""
    import synthadoc.cli.install as install_mod
    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    install_mod._write_registry({
        "my-wiki": {"path": str(tmp_path / "actual-location"), "demo": None, "installed": "2026-04-09"}
    })
    result = install_mod.resolve_wiki_path("my-wiki")
    assert result == tmp_path / "actual-location"


def test_resolve_wiki_path_falls_back_to_filesystem(tmp_path, monkeypatch):
    """An unregistered value is returned as-is (filesystem path)."""
    import synthadoc.cli.install as install_mod
    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    result = install_mod.resolve_wiki_path(str(tmp_path / "some-dir"))
    assert result == tmp_path / "some-dir"


def test_resolve_wiki_path_wrapper_in_main(tmp_path, monkeypatch):
    """_resolve_wiki_path in cli.main delegates to install.resolve_wiki_path (lines 25-26)."""
    import synthadoc.cli.install as install_mod
    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    from synthadoc.cli.main import _resolve_wiki_path
    result = _resolve_wiki_path(str(tmp_path / "my-wiki"))
    assert result == tmp_path / "my-wiki"


# ---------------------------------------------------------------------------
# demo list
# ---------------------------------------------------------------------------

def test_demo_list_shows_available_templates(tmp_path, monkeypatch):
    """demo list shows known demo names and marks installed ones."""
    import synthadoc.cli.install as install_mod
    monkeypatch.setattr(install_mod, "_DEMOS", {"history-of-computing": tmp_path})
    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    install_mod._write_registry({
        "history-of-computing": {"path": str(tmp_path / "history-of-computing"), "demo": "history-of-computing", "installed": "2026-04-09"}
    })

    result = runner.invoke(app, ["demo", "list"])
    assert result.exit_code == 0
    assert "history-of-computing" in result.output
    assert "installed" in result.output.lower()


def test_install_demo_fills_provenance_from_the_pages_own_citations(tmp_path, monkeypatch):
    """A demo ships pages that already carry ^[file:lines] markers; the provenance view reads
    claim_citations, so install must fill it or the view is empty for every demo page."""
    import asyncio
    import synthadoc.cli.install as install_mod
    import synthadoc.cli.plugin as plugin_mod
    from synthadoc.storage.log import AuditDB

    source = tmp_path / "tpl"
    (source / "wiki").mkdir(parents=True)
    (source / "wiki" / "page-a.md").write_text(
        "---\ntitle: A\n---\nA claim. ^[src.txt:1-2]\n", encoding="utf-8")
    monkeypatch.setattr(install_mod, "_DEMOS", {"my-demo": source})
    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    monkeypatch.setattr(install_mod, "_assign_wiki_port", lambda reserved, start=7070: 7070)
    monkeypatch.setattr(plugin_mod, "_install_dataview", lambda wiki_path: "skipped")

    result = runner.invoke(app, ["install", "my-demo", "--target", str(tmp_path), "--demo"])
    assert result.exit_code == 0, result.output

    db = AuditDB(tmp_path / "my-demo" / ".synthadoc" / "audit.db")
    rows = asyncio.run(db.list_citations(page_slug="page-a"))
    assert [(r["source_file"], r["line_start"], r["line_end"]) for r in rows] == [("src.txt", 1, 2)]


@pytest.mark.parametrize("demo", ["history-of-computing", "ai-research"])
def test_every_bundled_demo_page_with_citations_gets_provenance_rows(demo, tmp_path):
    """The real bundled demos: each page that has markers ends up with rows."""
    import asyncio, re, shutil
    from synthadoc.agents.citations import CITATION_RE
    from synthadoc.cli.install import _DEMOS
    from synthadoc.core.citation_backfill import backfill_claim_citations
    from synthadoc.storage.log import AuditDB

    dest = tmp_path / demo
    shutil.copytree(_DEMOS[demo], dest, ignore=shutil.ignore_patterns("_*", "__pycache__"))
    (dest / ".synthadoc").mkdir(exist_ok=True)
    asyncio.run(backfill_claim_citations(dest))
    db = AuditDB(dest / ".synthadoc" / "audit.db")
    expected = {p.stem for p in (dest / "wiki").glob("*.md")
                if CITATION_RE.search(p.read_text(encoding="utf-8"))}
    assert expected, "demo should carry citations"
    for slug in expected:
        assert asyncio.run(db.count_citations(page_slug=slug)) > 0, slug


def test_audit_backfill_citations_command(tmp_path, monkeypatch):
    """`synthadoc audit backfill-citations` repairs an existing wiki and is safe to re-run."""
    import synthadoc.cli.install as install_mod
    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    root = tmp_path / "w"
    (root / "wiki").mkdir(parents=True)
    (root / ".synthadoc").mkdir()
    (root / "wiki" / "p.md").write_text("Claim. ^[s.txt:1-1]\n", encoding="utf-8")
    install_mod._write_registry({"w": {"path": str(root), "port": 7070, "installed": "2026-01-01"}})

    first = runner.invoke(app, ["audit", "backfill-citations", "-w", "w"])
    assert first.exit_code == 0, first.output
    assert "1 citation" in first.output and "1 page" in first.output
    second = runner.invoke(app, ["audit", "backfill-citations", "-w", "w"])
    assert second.exit_code == 0
    assert "Nothing to backfill" in second.output
