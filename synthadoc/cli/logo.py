# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
"""Terminal banner and web index for Synthadoc."""
from __future__ import annotations

import os
import sys
from pathlib import Path

# ──────────────────────────────────────────────
#  ASCII art — open book inside a circular badge
# ──────────────────────────────────────────────
_LOGO = r"""
      .-+###############+-.
    .##                   ##.
   ##    .----.   .----.    ##
  ##    /######\ /######\    ##
  ##    |######| |######|    ##
  ##    | [SD] | | wiki |    ##
  ##    |######| |######|    ##
  ##    \######/ \######/    ##
   ##    '----'   '----'    ##
    '##                   ##'
      '-+###############+-'
"""

# Name banner (plain ASCII, no font rendering issues)
_NAME = r"""
  +--------------------------------------------+
  |   S Y N T H A D O C                       |
  |   Domain-agnostic LLM wiki engine          |
  +--------------------------------------------+
"""

from synthadoc import __version__ as _VERSION

_DEFAULT_SERVER_URL = "http://127.0.0.1:7070"

# ──────────────────────────────────────────────
#  ANSI helpers
# ──────────────────────────────────────────────
_GREEN  = "\033[32m"
_CYAN   = "\033[36m"
_YELLOW = "\033[33m"
_WHITE  = "\033[97m"
_DIM    = "\033[2m"
_BOLD   = "\033[1m"
_RESET  = "\033[0m"


def _color_supported() -> bool:
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return False
    return hasattr(sys.stdout, "isatty") and sys.stdout.isatty()


def _c(code: str, text: str, use_color: bool) -> str:
    return f"{code}{text}{_RESET}" if use_color else text


def _web_hint(port: int, wiki: str, in_container: bool, use_color: bool, https: bool = False) -> list[str]:
    if in_container:
        scheme = "https" if https else "http"
        return [_c(_YELLOW, "  Open the Query Agent Web-UI:", use_color),
                _c(_YELLOW, f"    {scheme}://localhost:{port}/app", use_color)]
    return [_c(_YELLOW, "  Launch Query Agent Web-UI:", use_color),
            _c(_YELLOW, f"    synthadoc web -w {Path(wiki).name}", use_color)]


# ──────────────────────────────────────────────
#  Public API
# ──────────────────────────────────────────────
def print_banner(
    port: int,
    wiki: str,
    version: str = _VERSION,
    mode: str = "HTTP + MCP",
    provider: str = "",
    model: str = "",
    llm_note: str = "",
    pid: int | None = None,
    display_name: str = "",
    in_container: bool = False,
    https: bool = False,
) -> None:
    """Print the startup banner to stdout.

    *display_name* is the label for the wiki (a container mounts every wiki at ``/wiki``, so the
    folder name says nothing). The ``synthadoc web`` command keeps using the folder name, which is
    what the CLI resolves. In a container there is no browser to launch, so the address is shown.
    """
    use_color = _color_supported()

    logo_lines = _LOGO.strip("\n").splitlines()
    llm_label = f"{provider}/{model}" if provider and model else provider or model or "unknown"
    if llm_note:
        llm_label = f"{llm_label} {llm_note}"
    info_lines = [
        _c(_BOLD + _WHITE,  f"  S Y N T H A D O C  {version}", use_color),
        _c(_DIM,            f"  {'-' * 32}", use_color),
        _c(_CYAN,           "  Domain-agnostic LLM wiki engine", use_color),
        "",
        _c(_WHITE,          f"  Mode:  {mode}", use_color),
        _c(_WHITE,          f"  Port:  {port}", use_color),
        _c(_WHITE,          f"  Wiki:  {display_name or Path(wiki).name}", use_color),
        _c(_WHITE,          f"  LLM:   {llm_label}", use_color),
        _c(_WHITE,          f"  PID:   {pid if pid is not None else os.getpid()}", use_color),
        "",
        *_web_hint(port, wiki, in_container, use_color, https),
    ]

    # Pad shorter list so we can zip
    n = max(len(logo_lines), len(info_lines))
    logo_lines += [""] * (n - len(logo_lines))
    info_lines += [""] * (n - len(info_lines))

    logo_width = max(len(l) for l in logo_lines)

    print()
    for logo_line, info_line in zip(logo_lines, info_lines):
        colored_logo = _c(_GREEN, f"{logo_line:<{logo_width}}", use_color)
        print(f"  {colored_logo}    {info_line}")
    print()
    sys.stdout.flush()           # without a terminal stdout is buffered, and `docker logs` showed no banner


def banner_text(version: str = _VERSION) -> str:
    """Return the plain-text banner (no ANSI) for README / web index."""
    logo_lines = _LOGO.strip("\n").splitlines()
    name_lines = _NAME.strip("\n").splitlines()

    lines: list[str] = []
    lines.append("")
    lines.extend(logo_lines)
    lines.append("")
    lines.extend(name_lines)
    lines.append(f"  Version {version}  —  Domain-agnostic LLM wiki engine")
    lines.append(f"  {_DEFAULT_SERVER_URL}")
    lines.append("")
    return "\n".join(lines)
