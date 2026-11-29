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


# ------------------------------------------------ one test per format found in review

def _os_error(path):
    """The text Python really produces, backslashes doubled and all."""
    return str(FileNotFoundError(2, "No such file or directory", path))


@pytest.mark.parametrize("path,name", [
    (r"C:\Users\bob\Other Stuff\x.pdf", "x.pdf"),
    (r"\\server\share\team\n.md", "n.md"),
    ("/home/bob/Other Stuff/x.pdf", "x.pdf"),
], ids=["windows", "unc", "posix"])
def test_a_real_oserror_message(root, path, name):
    seen = hide_server_paths(_os_error(path), root)
    assert seen == f"[Errno 2] No such file or directory: '{name}'"
    assert hide_server_paths(repr(path), root) == f"'{name}'"


@pytest.mark.parametrize("text,expected", [
    (r'{"p": "C:\\Users\\bob\\Stuff\\x.pdf"}', '{"p": "x.pdf"}'),
    (r"failed on C:\\Users\\bob\\x.pdf today", "failed on x.pdf today"),
    ("file:///home/bob/x.txt", "x.txt"),
    ("see file:///C%3A/Users/bob/My%20Docs/x%20y.txt now", "see x y.txt now"),
    (r"file://C:\Users\bob\x.txt", "x.txt"),
    ("path:/home/bob/x.md", "path:x.md"),
    (r"path:C:\Users\bob\x.md", "path:x.md"),
    (r"D:\data\x.txt, E:\other\y.txt", "x.txt, y.txt"),
    ("/srv/a/x.txt, /srv/b/y.txt", "x.txt, y.txt"),
    ("see ~/wikis/x.md", "see x.md"),
    ("~/x.md", "x.md"),
    (r"~\wikis\x.md", "x.md"),
    ("cannot read /home/bob/Other Stuff/x.pdf now", "cannot read x.pdf now"),
], ids=["json", "doubled-in-text", "file-uri", "file-uri-encoded", "file-uri-windows",
        "colon-posix", "colon-windows", "two-windows", "two-posix", "tilde", "tilde-short",
        "tilde-windows", "posix-space"])
def test_each_format(root, text, expected):
    assert hide_server_paths(text, root) == expected


def test_dictionary_keys_are_hidden_too(root):
    assert hide_server_paths({r"C:\Users\bob\x.txt": 1, "/home/bob/y.md": 2, 3: "n"}, root) == {
        "x.txt": 1, "y.md": 2, 3: "n"}


@pytest.mark.parametrize("text", [
    "ftp://host/a/b/c", "see http://localhost:7070/app/ now", "~5 minutes", "a ~ b",
    "read / write", "ratio:1/2",
])
def test_these_are_not_paths(root, text):
    assert hide_server_paths(text, root) == text
