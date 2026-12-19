# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""``[server] tls_cert`` and ``tls_key``: both absolute paths, or neither."""
import sys

import pytest

from synthadoc import errors
from synthadoc.config import load_config
from synthadoc.errors import ConfigError

HEAD = '[agents]\ndefault = { provider = "gemini", model = "m" }\n'
ABS = "C:/certs/wiki.pem" if sys.platform == "win32" else "/certs/wiki.pem"
ABS_KEY = "C:/certs/wiki.key" if sys.platform == "win32" else "/certs/wiki.key"


def _load(tmp_path, server_lines):
    f = tmp_path / "config.toml"
    f.write_text(HEAD + "[server]\n" + server_lines + "\n", encoding="utf-8")
    return load_config(project_config=f)


def test_tls_off_by_default(tmp_path):
    f = tmp_path / "config.toml"
    f.write_text(HEAD)
    cfg = load_config(project_config=f)
    assert cfg.server.tls_cert == "" and cfg.server.tls_key == ""


def test_both_set_are_read(tmp_path):
    cfg = _load(tmp_path, f'tls_cert = "{ABS}"\ntls_key = "{ABS_KEY}"')
    assert (cfg.server.tls_cert, cfg.server.tls_key) == (ABS, ABS_KEY)


def test_a_path_with_spaces_is_kept(tmp_path):
    spaced = ABS.replace("certs", "my certs")
    cfg = _load(tmp_path, f'tls_cert = "{spaced}"\ntls_key = "{spaced}"')
    assert cfg.server.tls_cert == spaced


@pytest.mark.parametrize("lines,missing", [
    (f'tls_cert = "{ABS}"', "tls_key"),
    (f'tls_key = "{ABS_KEY}"', "tls_cert"),
])
def test_only_one_set_is_an_error(tmp_path, lines, missing):
    with pytest.raises(ConfigError) as exc:
        _load(tmp_path, lines)
    assert exc.value.code == "ERR-CFG-007" and missing in str(exc.value)


def test_a_relative_path_is_an_error(tmp_path):
    with pytest.raises(ConfigError) as exc:
        _load(tmp_path, 'tls_cert = "certs/a.pem"\ntls_key = "certs/a.key"')
    assert exc.value.code == "ERR-CFG-007" and "absolute" in str(exc.value)


def test_a_wrong_type_is_an_error(tmp_path):
    with pytest.raises(ConfigError) as exc:
        _load(tmp_path, f'tls_cert = 5\ntls_key = "{ABS_KEY}"')
    assert exc.value.code == "ERR-CFG-007"


def test_errors_module_lists_the_code():
    assert errors.CFG_INVALID_TLS == "ERR-CFG-007"
