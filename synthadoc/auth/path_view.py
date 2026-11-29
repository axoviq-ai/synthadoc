# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""What a caller who is not an admin sees instead of a server path.

Inside the wiki a path becomes relative to it; elsewhere only the file name is left. This
is display only: nothing stored is changed.

It works on free text, so it errs towards hiding: a sentence that merely looks like a path
may be shortened.
"""
from __future__ import annotations

import re
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import unquote

# One separator, as written or as Python and JSON write it inside quotes (``\\``).
_SEP = r"(?:\\{1,2}|/)"
_FILE_URI_RE = re.compile(r"""file:[\\/]+[^\s'"<>|]+""", re.IGNORECASE)
# A whole quoted path, which is how OSError and JSON give one: spaces are unambiguous.
_QUOTED_RE = re.compile(
    r"""(['"])((?:[A-Za-z]:[\\/]|\\\\|~[\\/]|/(?!/))[^'"\n]*)\1""")
# A drive or UNC path. Folder names may contain spaces; the last part ends at one.
_WINDOWS_RE = re.compile(
    rf"""(?<![\w])(?:[A-Za-z]:{_SEP}|\\{{2,4}}[\w.$-]+{_SEP})"""
    rf"""(?:[^\\/\n'"|:]+{_SEP})*([^\\/\s'"|,;]*)""")
# A folder name may contain single spaces, but a separator never follows a space.
_FOLDER = r"""[^\\/\s'"|:]+(?: [^\\/\s'"|:]+)*"""
_HOME_RE = re.compile(rf"""(?<![\w])~[\w.-]*[\\/]+(?:{_FOLDER}[\\/]+)*([^\\/\s'"|,;]*)""")
# An absolute POSIX path with at least one folder. ``(?!/)`` and the look-behind leave URLs,
# relative paths and "and/or" alone, while still catching ``path:/home/...``.
_POSIX_RE = re.compile(
    rf"""(?<![\w/.\\~-])/(?!/)(?:{_FOLDER}/)+([^/\s'"|,;]*)""")
# A second path later in the same text.
_ANOTHER_RE = re.compile(r"""[\s,;](?:[A-Za-z]:[\\/]|\\\\|~[\\/]|/(?!/)\w)""")


def _name(path: str) -> str:
    return re.split(r"[\\/]+", path.rstrip("\\/"))[-1]


def _inside(text: str, root: Path) -> str:
    """Make every mention of a path under *root* relative to it."""
    forms = {str(root), root.as_posix(), str(root).replace("\\", "\\\\")}
    flags = re.IGNORECASE if "\\" in str(root) else 0
    for form in sorted(forms, key=len, reverse=True):
        under = re.compile(re.escape(form) + r"""[\\/]+([^'"\n|]*)""", flags)
        text = under.sub(lambda m: m.group(1).replace("\\\\", "/").replace("\\", "/"), text)
        text = re.sub(re.escape(form) + r"(?![\w.-])", lambda _: root.name, text, flags=flags)
    return text


def _quoted(match: "re.Match[str]") -> str:
    quote, path = match.group(1), match.group(2)
    if path.startswith("/") and path.count("/") < 2:
        return match.group(0)                       # "/query" and the like
    return f"{quote}{_name(path)}{quote}"


def _text(text: str, root: Path) -> str:
    text = _inside(text, root)
    text = _FILE_URI_RE.sub(lambda m: _name(unquote(m.group(0)[len("file:"):])), text)
    text = _QUOTED_RE.sub(_quoted, text)
    whole = "\n" not in text and "://" not in text and not _ANOTHER_RE.search(text) and (
        PureWindowsPath(text).is_absolute() or (text.startswith("/") and text.count("/") > 1))
    if whole:
        return _name(text)
    for pattern in (_WINDOWS_RE, _HOME_RE, _POSIX_RE):
        text = pattern.sub(r"\1", text)
    return text


def hide_server_paths(value: Any, wiki_root: Path) -> Any:
    """A copy of *value* (text, or nested dicts and lists) without server paths."""
    if isinstance(value, str):
        return _text(value, Path(wiki_root))
    if isinstance(value, dict):
        return {hide_server_paths(k, wiki_root): hide_server_paths(v, wiki_root)
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [hide_server_paths(v, wiki_root) for v in value]
    return value
