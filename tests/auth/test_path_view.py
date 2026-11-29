# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
from __future__ import annotations

import pytest

from synthadoc.auth.path_view import hide_server_paths


@pytest.fixture
def root(tmp_path):
    return tmp_path / "My Wiki"


def test_paths_inside_the_wiki_become_relative(root):
    source = str(root / "raw_sources" / "a b.pdf")
    assert hide_server_paths(source, root) == "raw_sources/a b.pdf"
    assert hide_server_paths(str(root), root) == "My Wiki"
    message = f"Source file is empty: {source}"
    assert hide_server_paths(message, root) == "Source file is empty: raw_sources/a b.pdf"
    assert hide_server_paths(f"cannot read {root.as_posix()}/wiki/x.md", root) == (
        "cannot read wiki/x.md")


@pytest.mark.parametrize("text,expected", [
    (r"C:\Users\bob\secret\plan.pdf", "plan.pdf"),
    ("/home/bob/secret/plan.pdf", "plan.pdf"),
    (r"Source not found: D:\data\private\q3.xlsx", "Source not found: q3.xlsx"),
    ("Source not found: /srv/data/private/q3.xlsx", "Source not found: q3.xlsx"),
    (r"\\server\share\team\notes.md", "notes.md"),
])
def test_paths_elsewhere_keep_only_the_file_name(root, text, expected):
    assert hide_server_paths(text, root) == expected


@pytest.mark.parametrize("text", [
    "https://example.com/a/b/c.pdf", "http://127.0.0.1:7070/app/x", "raw_sources/a.txt",
    "search for: and/or choices", "yes / no", "ratio 3/4", "",
])
def test_other_text_is_left_alone(root, text):
    assert hide_server_paths(text, root) == text


def test_nested_values_are_walked_and_the_original_kept(root):
    payload = {"payload": {"source": str(root / "a.txt"), "force": False},
               "result": [str(root / "wiki" / "p.md"), 3, None]}
    seen = hide_server_paths(payload, root)
    assert seen == {"payload": {"source": "a.txt", "force": False},
                    "result": ["wiki/p.md", 3, None]}
    assert payload["payload"]["source"] == str(root / "a.txt")
