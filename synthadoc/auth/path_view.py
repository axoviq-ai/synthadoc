# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""What a caller who is not an admin sees instead of a server path.

Inside the wiki a path becomes relative to it; elsewhere only the file name is left. This
is display only: nothing stored is changed.
"""
from __future__ import annotations

import re
from pathlib import Path, PureWindowsPath
from typing import Any

# A drive or UNC path. Directory names may contain spaces; the last part ends at one.
_WINDOWS_RE = re.compile(
    r"""(?<![\w])(?:[A-Za-z]:[\\/]|\\\\[\w.$-]+\\)(?:[^\\/\n'"|:]+[\\/])*([^\\/\s'"|]*)""")
# An absolute POSIX path with at least one folder. The look-behind leaves URLs, relative
# paths and "and/or" alone.
_POSIX_RE = re.compile(r"""(?<![\w:/.\\-])/(?:[^/\s'"|:]+/)+([^/\s'"|]*)""")


def _inside(text: str, root: Path) -> str:
    """Make every mention of a path under *root* relative to it."""
    forms = {str(root), root.as_posix(), str(root).replace("\\", "\\\\")}
    flags = re.IGNORECASE if "\\" in str(root) else 0
    for form in sorted(forms, key=len, reverse=True):
        under = re.compile(re.escape(form) + r"""[\\/]+([^'"\n|]*)""", flags)
        text = under.sub(lambda m: m.group(1).replace("\\\\", "/").replace("\\", "/"), text)
        text = re.sub(re.escape(form) + r"(?![\w.-])", lambda _: root.name, text, flags=flags)
    return text


def _text(text: str, root: Path) -> str:
    text = _inside(text, root)
    whole = "\n" not in text and "://" not in text and (
        PureWindowsPath(text).is_absolute() or (text.startswith("/") and text.count("/") > 1))
    if whole:
        return re.split(r"[\\/]", text.rstrip("\\/"))[-1]
    return _POSIX_RE.sub(r"\1", _WINDOWS_RE.sub(r"\1", text))


def hide_server_paths(value: Any, wiki_root: Path) -> Any:
    """A copy of *value* (text, or nested dicts and lists) without server paths."""
    if isinstance(value, str):
        return _text(value, Path(wiki_root))
    if isinstance(value, dict):
        return {k: hide_server_paths(v, wiki_root) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [hide_server_paths(v, wiki_root) for v in value]
    return value
