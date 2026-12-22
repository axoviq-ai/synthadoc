# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
import io
import sys
import pytest
from synthadoc.cli.logo import (
    _c, _color_supported, _GREEN, _RESET, banner_text, print_banner,
)


def test_banner_text_contains_synthadoc():
    text = banner_text()
    assert "SYNTHADOC" in text or "S Y N T H A D O C" in text


def test_banner_text_contains_version():
    from synthadoc import __version__
    text = banner_text(version=__version__)
    assert __version__ in text


def test_banner_text_is_plain_ascii():
    text = banner_text()
    assert "\033[" not in text


def test_c_applies_code_when_color_enabled():
    result = _c(_GREEN, "hello", True)
    assert result == f"{_GREEN}hello{_RESET}"


def test_c_returns_plain_text_when_color_disabled():
    result = _c(_GREEN, "hello", False)
    assert result == "hello"


def test_color_not_supported_with_no_color_env(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    assert _color_supported() is False


def test_color_not_supported_with_dumb_term(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "dumb")
    assert _color_supported() is False


def test_print_banner_outputs_port_and_wiki(monkeypatch, capsys):
    monkeypatch.setenv("NO_COLOR", "1")
    print_banner(port=8080, wiki="test-wiki", version="0.1.0")
    captured = capsys.readouterr().out
    assert "8080" in captured
    assert "test-wiki" in captured


def test_print_banner_includes_mode(monkeypatch, capsys):
    monkeypatch.setenv("NO_COLOR", "1")
    print_banner(port=7070, wiki="w", mode="HTTP only")
    captured = capsys.readouterr().out
    assert "HTTP only" in captured


def test_color_supported_checks_isatty_when_no_env_overrides(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("TERM", raising=False)
    result = _color_supported()
    assert isinstance(result, bool)


def test_print_banner_appends_llm_note(monkeypatch, capsys):
    monkeypatch.setenv("NO_COLOR", "1")
    print_banner(port=8080, wiki="w", provider="gemini", model="2.5-flash", llm_note="(streaming)")
    captured = capsys.readouterr().out
    assert "(streaming)" in captured


def test_banner_shows_the_display_name_but_keeps_the_folder_name_for_the_web_command(monkeypatch, capsys):
    """In Docker every wiki is mounted at /wiki; the label must be the name the person chose."""
    monkeypatch.setenv("NO_COLOR", "1")
    print_banner(port=7070, wiki="/home/me/wikis/hoc", display_name="History of Computing")
    out = capsys.readouterr().out
    assert "Wiki:  History of Computing" in out
    assert "synthadoc web -w hoc" in out


def test_banner_in_a_container_gives_the_address_not_a_command_it_cannot_run(monkeypatch, capsys):
    monkeypatch.setenv("NO_COLOR", "1")
    print_banner(port=7071, wiki="/wiki", display_name="History of Computing", in_container=True)
    out = capsys.readouterr().out
    assert "http://localhost:7071/app" in out
    assert "synthadoc web" not in out and "-w wiki" not in out


def test_banner_in_a_container_gives_an_https_address_when_the_server_serves_https(monkeypatch, capsys):
    monkeypatch.setenv("NO_COLOR", "1")
    print_banner(port=7070, wiki="/wiki", in_container=True, https=True)
    out = capsys.readouterr().out
    assert "https://localhost:7070/app" in out and "http://localhost" not in out


def test_banner_is_flushed_so_docker_logs_show_it_without_a_terminal(monkeypatch):
    """Without a tty Python buffers stdout; `docker logs` then showed no banner and no web address."""
    import io

    class _Pipe(io.StringIO):
        flushes = 0

        def flush(self):
            _Pipe.flushes += 1
            super().flush()

    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setattr("sys.stdout", _Pipe())
    print_banner(port=7070, wiki="/wiki", in_container=True)
    assert _Pipe.flushes >= 1
