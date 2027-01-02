# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""A backup made in a container records the wiki's name as the path "/wiki".

Restore joins --target with that name, and an absolute name replaces the target: the restore
went to /wiki whatever --target said, as root-owned data in the container or a PermissionError.
"""
import json
import socket
import zipfile
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from synthadoc.cli.main import app
from synthadoc.core.backup_engine import create_backup, read_manifest

runner = CliRunner()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# A restore over an existing wiki refuses while something answers on that wiki's port, so the tests
# must not use a fixed one: a server on the machine running them (the demo wiki's 7071) would fail them.
PORT = _free_port()


def _wiki(tmp_path: Path) -> Path:
    root = tmp_path / "src"
    (root / "wiki").mkdir(parents=True)
    (root / "wiki" / "page1.md").write_text("# Page 1", encoding="utf-8")
    (root / ".synthadoc").mkdir()
    (root / ".synthadoc" / "config.toml").write_text("[server]\nport = 7070\n", encoding="utf-8")
    return root


def _backup(root: Path, out: Path, wiki_name: str) -> Path:
    return create_backup(wiki_root=root, output_dir=out, wiki_name=wiki_name,
                         synthadoc_version="1.6.0", db_schema_version=1, cache_version="1")


def _restore(zip_path: Path, *extra: str):
    with patch("synthadoc.cli.backup._read_registry", return_value={}), \
         patch("synthadoc.cli.backup._write_registry"), \
         patch("synthadoc.cli.backup._get_reserved_ports", return_value=set()), \
         patch("synthadoc.cli.backup._apply_schedules"):
        return runner.invoke(app, ["restore", str(zip_path), "--port", str(PORT), *extra])


def test_a_new_backup_records_the_short_name_not_the_path(tmp_path):
    zip_path = _backup(_wiki(tmp_path), tmp_path / "out", "/wiki")
    assert read_manifest(zip_path)["wiki_name"] == "wiki"


def test_a_backup_already_made_with_a_path_name_restores_under_target(tmp_path):
    """Backups taken in Docker before the fix hold "/wiki" in the manifest."""
    zip_path = _backup(_wiki(tmp_path), tmp_path / "out", "hoc")
    old = tmp_path / "old.zip"
    with zipfile.ZipFile(zip_path) as src, zipfile.ZipFile(old, "w") as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "manifest.json":
                manifest = json.loads(data)
                manifest["wiki_name"] = "/wiki"
                data = json.dumps(manifest).encode()
            dst.writestr(item.filename, data)
    target = tmp_path / "r"
    # checksum covers the content, not the manifest, so the edited manifest still validates
    result = _restore(old, "--target", str(target))
    assert result.exit_code == 0, result.output
    assert (target / "wiki" / "wiki" / "page1.md").exists()
    assert "Restoring 'wiki' to" in result.output


def test_name_still_overrides(tmp_path):
    zip_path = _backup(_wiki(tmp_path), tmp_path / "out", "/wiki")
    target = tmp_path / "r"
    result = _restore(zip_path, "--target", str(target), "--name", "restored")
    assert result.exit_code == 0, result.output
    assert (target / "restored" / "wiki" / "page1.md").exists()


def test_restore_refuses_a_folder_that_already_holds_a_wiki(tmp_path):
    """Extracting over a wiki mixes old and new files, and overwrites audit.db under a running
    server. It must stop unless the person says --force."""
    zip_path = _backup(_wiki(tmp_path), tmp_path / "out", "hoc")
    target = tmp_path / "r"
    assert _restore(zip_path, "--target", str(target), "--name", "live").exit_code == 0
    page = target / "live" / "wiki" / "page1.md"
    page.write_text("# edited since the backup", encoding="utf-8")

    result = _restore(zip_path, "--target", str(target), "--name", "live")

    assert result.exit_code != 0
    assert "already holds a wiki" in result.output and "--force" in result.output
    assert page.read_text(encoding="utf-8") == "# edited since the backup"


def test_force_restores_over_an_existing_wiki(tmp_path):
    zip_path = _backup(_wiki(tmp_path), tmp_path / "out", "hoc")
    target = tmp_path / "r"
    _restore(zip_path, "--target", str(target), "--name", "live")
    page = target / "live" / "wiki" / "page1.md"
    page.write_text("# edited since the backup", encoding="utf-8")

    result = _restore(zip_path, "--target", str(target), "--name", "live", "--force")

    assert result.exit_code == 0, result.output
    assert page.read_text(encoding="utf-8") == "# Page 1"


def test_an_existing_empty_or_non_wiki_folder_is_fine(tmp_path):
    zip_path = _backup(_wiki(tmp_path), tmp_path / "out", "hoc")
    target = tmp_path / "r"
    (target / "live").mkdir(parents=True)
    (target / "live" / "notes.txt").write_text("not a wiki", encoding="utf-8")
    assert _restore(zip_path, "--target", str(target), "--name", "live").exit_code == 0
