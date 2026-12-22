# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""A backup holds the whole wiki, audit.db included, so only its owner may read or replace it.

Inside a container the wiki's name resolves to the path "/wiki"; the old file name then held a
slash, which made "synthadoc-backup-" a folder of its own, created with the process umask
(777 under ``docker exec``) around a zip created the same way (666).
"""
import os
import zipfile
from pathlib import Path

from synthadoc.core import backup_engine
from synthadoc.core.backup_engine import create_backup


def _wiki(tmp_path):
    root = tmp_path / "w"
    (root / "wiki").mkdir(parents=True)
    (root / "wiki" / "p.md").write_text("# P", encoding="utf-8")
    (root / ".synthadoc").mkdir()
    (root / ".synthadoc" / "config.toml").write_text("[server]\nport = 7070\n", encoding="utf-8")
    return root


def _backup(root, out, name):
    return create_backup(wiki_root=root, output_dir=out, wiki_name=name, synthadoc_version="1.6.0",
                         db_schema_version=1, cache_version="1")


def test_a_wiki_named_by_a_path_still_gives_one_zip_in_the_output_folder(tmp_path):
    out = tmp_path / "out"
    zip_path = _backup(_wiki(tmp_path), out, "/wiki")
    assert zip_path.parent == out
    assert zip_path.name.startswith("synthadoc-backup-wiki-") and zip_path.suffix == ".zip"
    assert [p.name for p in out.iterdir()] == [zip_path.name]
    assert zipfile.is_zipfile(zip_path)


def test_a_windows_style_path_name_gives_the_last_part(tmp_path):
    zip_path = _backup(_wiki(tmp_path), tmp_path / "out", "C:\\wikis\\hoc")
    assert zip_path.name.startswith("synthadoc-backup-hoc-")


def test_the_output_folder_is_created_for_its_owner_only(tmp_path, monkeypatch):
    made = []
    real = Path.mkdir

    def spy(self, mode=0o777, parents=False, exist_ok=False):
        made.append((self.name, mode))
        return real(self, mode, parents, exist_ok)

    monkeypatch.setattr(Path, "mkdir", spy)
    _backup(_wiki(tmp_path), tmp_path / "newout" / "nested", "hoc")
    assert ("newout", 0o700) in made and ("nested", 0o700) in made


def test_the_zip_is_created_for_its_owner_only(tmp_path, monkeypatch):
    opened = []
    real = os.open

    def spy(path, flags, mode=0o777, **kw):
        opened.append((Path(path).suffix, mode))
        return real(path, flags, mode, **kw)

    monkeypatch.setattr(backup_engine.os, "open", spy)
    _backup(_wiki(tmp_path), tmp_path / "out", "hoc")
    assert (".zip", 0o600) in opened
