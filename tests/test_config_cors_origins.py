# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""``[server] cors_origins``: full origins only."""
import pytest

from synthadoc.config import load_config

HEAD = '[agents]\ndefault = { provider = "gemini", model = "m" }\n'


def _load(tmp_path, value):
    f = tmp_path / "config.toml"
    f.write_text(HEAD + f"[server]\ncors_origins = {value}\n")
    return load_config(project_config=f)


def test_the_default_is_empty(tmp_path):
    f = tmp_path / "config.toml"
    f.write_text(HEAD)
    assert load_config(project_config=f).server.cors_origins == []


def test_full_origins_are_accepted_and_normalised(tmp_path):
    cfg = _load(tmp_path, '["https://Dev.example.com:8443", "http://localhost:5173"]')
    assert cfg.server.cors_origins == ["https://dev.example.com:8443", "http://localhost:5173"]


@pytest.mark.parametrize("value", [
    '"*"', '["*"]', '["https://*.example.com"]', '["dev.example.com"]', '["localhost:5173"]',
    '["https://dev.example.com/app"]', '["ftp://dev.example.com"]', '[""]', '[1]',
    '["https://dev.example.com?x=1"]', '["https://user@dev.example.com"]'])
def test_anything_else_is_a_config_error(tmp_path, value):
    with pytest.raises(ValueError, match="cors_origins"):
        _load(tmp_path, value)


def test_default_ports_are_dropped_because_browsers_do_not_send_them(tmp_path):
    cfg = _load(tmp_path, '["http://x.example.com:80", "https://y.example.com:443", "https://z.example.com:80"]')
    assert cfg.server.cors_origins == ["http://x.example.com", "https://y.example.com",
                                       "https://z.example.com:80"]
