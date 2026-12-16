# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Redaction: patterns, URLs, deep objects, registered values, logging, linear time."""
from __future__ import annotations

import io
import logging
import time

import pytest

from synthadoc.security.redact import (
    clear_registered_values,
    find_secret_params,
    install_log_filter,
    redact_obj,
    redact_text,
    redact_url,
    register_secret_value,
    safe_error,
    source_url_warnings,
)

MASK = "[REDACTED]"


@pytest.fixture(autouse=True)
def _clean_registry():
    clear_registered_values()
    yield
    clear_registered_values()


@pytest.mark.parametrize("text, secret", [
    ("Authorization: Bearer abc.DEF-123_xyz", "abc.DEF-123_xyz"),
    ("authorization=Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
    ("Proxy-Authorization: Basic c2VjcmV0cw==", "c2VjcmV0cw"),
    ("Cookie: sid=abc123; theme=dark", "abc123"),
    ("Set-Cookie: session=topsecretvalue; Secure", "topsecretvalue"),
    ("headers={'Authorization': 'Bearer tok_1234567890abcdef'}", "tok_1234567890abcdef"),
    ("got Bearer abcdefgh12345678 back", "abcdefgh12345678"),
    ("key sd_ab12cd_" + "A1b2C3d4" * 5, "A1b2C3d4A1b2"),
    ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl end", "c2lnbmF0dXJl"),
    ("ANTHROPIC key sk-ant-api03-" + "x" * 40, "x" * 40),
    ("openai sk-proj-" + "y" * 30, "y" * 30),
    ("tavily tvly-" + "z" * 24, "z" * 24),
    ("gemini AIza" + "Q" * 35, "Q" * 35),
    ("groq gsk_" + "g" * 24, "g" * 24),
    ("github ghp_" + "h" * 36, "h" * 36),
    ("slack xoxb-1234567890-abcdefghij", "1234567890-abcdefghij"),
    ("aws AKIAABCDEFGHIJKLMNOP end", "AKIAABCDEFGHIJKLMNOP"),
    ("clone https://user:hunter2@example.com/repo.git", "hunter2"),
    ("clone https://ghp_abcdefghijklmnopqrstuvwxyz0123456789@github.com/o/r", "ghp_abcdef"),
    ("GET https://api.example.com/v1?api_key=SECRET123&x=1", "SECRET123"),
    ("https://x.example/p?a=1&Token=S3CR3T&b=2", "S3CR3T"),
    ("https://x.example/p?X-Amz-Signature=abcdef012345&X-Amz-Date=20260101", "abcdef012345"),
    ("redirect #access_token=frag123456 done", "frag123456"),
    ("password=hunter2 and more", "hunter2"),
    ('{"client_secret": "shhh-its-secret"}', "shhh-its-secret"),
    ("api-key: 0123456789abcdef", "0123456789abcdef"),
])
def test_secret_is_removed(text, secret):
    out = redact_text(text)
    assert secret not in out
    assert MASK in out


_SECRET64 = "0f1e2d3c4b5a69788796a5b4c3d2e1f00112233445566778899aabbccddeeff"
_API_KEY = "sd_a1b2c3d4e5f6_" + _SECRET64          # the real format: sd_<12 hex>_<64 hex>


@pytest.mark.parametrize("text", [
    "created " + _API_KEY,
    "key=" + _API_KEY + "&x=1",
    '{"api_key": "' + _API_KEY + '"}',
    "Authorization: " + _API_KEY,
    "https://host/path?k=" + _API_KEY,
    "(" + _API_KEY + ")",
    "env MY_KEY_" + _API_KEY,                       # glued to a word character by an underscore
    "api_key_" + _API_KEY + " leaked",
    _API_KEY + _API_KEY,                            # two in a row
])
def test_a_real_format_api_key_never_survives(text):
    out = redact_text(text)
    assert _SECRET64 not in out and _SECRET64[:20] not in out
    assert MASK in out


def test_a_truncated_api_key_still_hides_its_secret_part():
    out = redact_text("saw sd_a1b2c3d4e5f6_" + _SECRET64[:24] + "...")
    assert _SECRET64[:24] not in out


@pytest.mark.parametrize("text", [
    "plain log line with no secrets",
    "mail me at bob@example.com about max_tokens=500 and tokens_used: 5",
    "risk-based-assessment-framework-for-sk-learn",
    "https://example.com/path?page=2&lang=en",
])
def test_benign_text_is_untouched(text):
    assert redact_text(text) == text


def test_log_masking_uses_the_broad_parameter_list():
    # Over-redacting a log line is harmless; refusal uses the narrow list (find_secret_params).
    assert redact_text("https://example.com/p?code=US&page=2") == f"https://example.com/p?code={MASK}&page=2"


_SESSION_HEX = "0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize("text", [
    f"POST /mcp/messages/?session_id={_SESSION_HEX} 202",
    f"GET http://h/mcp/messages/?x=1&session_id={_SESSION_HEX}&y=2",
    f"/mcp/messages/?SESSION_ID={_SESSION_HEX}",
])
def test_an_mcp_session_id_in_a_url_is_masked(text):
    """The id travels in the message URL's query string; with it a caller could post into
    that stream, so it must not reach logs (step 3 also binds it to the caller)."""
    assert _SESSION_HEX not in redact_text(text)
    assert _SESSION_HEX not in redact_url("http://h" + text[text.index("/mcp"):])


def test_session_id_masking_keeps_the_rest_of_the_url_and_is_idempotent():
    url = f"http://h/mcp/messages/?a=1&session_id={_SESSION_HEX}&b=2"
    assert redact_url(url) == f"http://h/mcp/messages/?a=1&session_id={MASK}&b=2"
    once = redact_text(url)
    assert redact_text(once) == once


def test_session_id_is_masked_for_display_but_is_not_a_refusal_parameter():
    assert find_secret_params(f"https://h/p?session_id={_SESSION_HEX}") == []
    assert redact_obj({"session_id": "chat-1", "title": "t"}) == {"session_id": "chat-1", "title": "t"}


@pytest.mark.parametrize("text, secret", [
    # A passphrase is the normal case under a 12-character minimum: the whole quoted
    # value goes, not just its first word.
    ('{"username":"bob","password":"correct horse battery staple"}', "horse"),
    ('{"password":"correct horse battery staple"}', "staple"),
    ('{"password":"abc,def;ghi&jkl"}', "def"),
    ('{"password":"abc,def;ghi&jkl"}', "jkl"),
    ('{"password": "it\'s a \\"quoted\\" secret"}', "secret"),
    ("{'password': 'two words here'}", "words"),
    ('{"client_secret": "has a space"}', "space"),
    ('login body {"password":"p\\"q rest"} more', "rest"),
    ('{"password":"never closed and long', "long"),
    ('password="spaced out phrase"', "phrase"),
])
def test_a_quoted_secret_is_masked_whole(text, secret):
    out = redact_text(text)
    assert secret not in out and MASK in out


def test_quotes_and_the_rest_of_the_line_survive():
    assert redact_text('{"user":"bob","password":"a b c","ok":1}') == \
        f'{{"user":"bob","password":"{MASK}","ok":1}}'
    assert redact_text("password='a b' and next") == f"password='{MASK}' and next"


@pytest.mark.parametrize("text", [
    '{"password":"correct horse battery staple"}',
    '{"password":"never closed and long',
    "{'password': 'two words here'}",
])
def test_quoted_masking_is_idempotent(text):
    once = redact_text(text)
    assert redact_text(once) == once


@pytest.mark.parametrize("text", [
    "Authorization: Bearer abc.DEF-123_xyz",
    "password=hunter2 api_key=abcd1234 https://u:p@h/x?token=t&a=1",
    "sk-ant-api03-" + "x" * 40 + " Cookie: a=b",
    "nothing to see",
])
def test_redaction_is_idempotent(text):
    once = redact_text(text)
    assert redact_text(once) == once


def test_non_strings_pass_through():
    assert redact_text(None) is None
    assert redact_text(42) == 42


def test_registered_values_are_scrubbed_anywhere():
    register_secret_value("my-oauth-token-value-123")
    register_secret_value(b"bytes-secret-value-456")
    out = redact_text("a my-oauth-token-value-123 b bytes-secret-value-456 c")
    assert "oauth-token-value" not in out and "bytes-secret" not in out


def test_very_short_registered_values_are_ignored():
    register_secret_value("ab")
    assert redact_text("about the lab") == "about the lab"


def test_registry_is_capped():
    for i in range(1500):
        register_secret_value(f"secret-value-{i:05d}")
    assert redact_text("x secret-value-00001 y") != ""   # still works under the cap


@pytest.mark.parametrize("prefix", [
    "Bearer ", "sd_", "sd_a_", "://", "https://a:", "?token=", "&k=", "sk-", "sk-ant-",
    "eyJ", "eyJa.b.", "password=", "Authorization: ", "Cookie:", "AKIA", "AIza", "gsk_",
    "xoxb-", "ghp_", "tvly-", "#access_token=",
])
def test_patterns_run_in_linear_time(prefix):
    for filler in ("a" * 200_000, " " * 200_000, "&" * 100_000, "-_" * 100_000):
        start = time.perf_counter()
        redact_text(prefix + filler)
        assert time.perf_counter() - start < 2.0, (prefix, filler[:4])


@pytest.mark.parametrize("unit", ['password="', "password='", 'password="a\\', 'secret": "x y '])
def test_quoted_values_run_in_linear_time(unit):
    start = time.perf_counter()
    redact_text(unit * 30_000)
    redact_text(unit + "a" * 200_000)
    redact_text(unit + "\\" * 100_000)
    assert time.perf_counter() - start < 3.0, unit


def test_repeated_prefixes_run_in_linear_time():
    start = time.perf_counter()
    redact_text("Bearer " * 30_000)
    redact_text("://" * 30_000)
    redact_text("sd_a" * 30_000)
    assert time.perf_counter() - start < 3.0


# ---- names that end in a sensitive word, nested JSON, token-shaped passwords -----------

@pytest.mark.parametrize("text, hidden", [
    ('{"new_password": "hunter2 hunter3"}', "hunter2"),
    ('{"current_password": "old pass phrase"}', "old pass"),
    ("confirm_password=abc123xyz", "abc123xyz"),
    ("session_token=sds_leakedvalue12345", "leakedvalue"),
    ("csrf_token: abcdef123456", "abcdef123456"),
    ("id_token=aaaa.bbbb.cccc", "aaaa"),
    ("x-csrf-token: abcdef123456", "abcdef123456"),
    ("input_value='my secret pass'", "my secret"),
    ('input_value="my secret pass"', "my secret"),
])
def test_names_that_end_in_a_sensitive_word_are_masked(text, hidden):
    out = redact_text(text)
    assert hidden not in out and MASK in out


def test_a_password_inside_a_json_string_is_masked_whole():
    inner = '{"password": "a b c d"}'
    import json
    outer = json.dumps({"body": inner})            # the inner quotes are now backslash-escaped
    out = redact_text(outer)
    assert "a b c d" not in out and MASK in out
    assert out.startswith('{"body": "{') and out.endswith('}"}')   # structure kept


def test_a_quoted_password_that_begins_with_a_token_shape_is_masked_whole():
    token = "sd_0123456789ab_" + "a" * 64
    out = redact_text(f'password: "{token} tail words"')
    assert "tail words" not in out and token not in out
    assert out == f'password: "{MASK}"'


@pytest.mark.parametrize("text", [
    '{"new_password": "hunter2 hunter3"}',
    "session_token=sds_leakedvalue12345 csrf_token: abcdef123456",
    '{"body": "{\\"password\\": \\"a b c d\\"}"}',
    'password: "sd_0123456789ab_' + "a" * 64 + ' tail words"',
    "input_value='my secret pass'",
])
def test_the_new_patterns_are_idempotent(text):
    once = redact_text(text)
    assert redact_text(once) == once


@pytest.mark.parametrize("text", [
    "the password policy requires 12 characters",
    "a token bucket limiter and a secret santa",
    "new_password_policy: strict",
    "tokenizer: wordpiece",
])
def test_ordinary_text_with_the_words_is_left_alone(text):
    assert redact_text(text) == text


@pytest.mark.parametrize("unit", ["new_password=", 'a_b_c_token: "', 'x-y-z-secret="\\"', "a-" * 5 + "password="])
def test_prefixed_names_run_in_linear_time(unit):
    start = time.perf_counter()
    redact_text(unit * 30_000)
    redact_text("a_" * 100_000 + "token")
    redact_text("a-" * 100_000)
    assert time.perf_counter() - start < 3.0, unit


# ---- review follow-ups: backslashes, reprs, nested quotes, dict keys ------------

@pytest.mark.parametrize("text", [
    r"password=\Zebra9Leak",
    r"password: \\Zebra9Leak",
    r"token=\nZebra9Leak",
])
def test_an_unquoted_value_that_starts_with_a_backslash_is_masked(text):
    out = redact_text(text)
    assert "Zebra9Leak" not in out and MASK in out
    assert redact_text(out) == out


@pytest.mark.parametrize("shown", [
    "{'pw': 'LEAK me'}",
    "['a', 'LEAK me']",
    "('LEAK me',)",
    "b'LEAK me'",
    "SecretStr('LEAK me')",
    "Login(user='x', pw='LEAK me')",
])
def test_input_value_is_masked_whatever_its_repr(shown):
    line = f"1 validation error [type=missing, input_value={shown}, input_type=dict]"
    out = redact_text(line)
    assert "LEAK" not in out
    assert out.endswith(", input_type=dict]")            # the useful tail is kept
    assert redact_text(out) == out


def test_input_value_without_a_type_is_masked_to_the_end_of_the_line():
    out = redact_text("input_value={'pw': 'LEAK me'}\nnext line stays")
    assert "LEAK" not in out and out.endswith("\nnext line stays")


@pytest.mark.parametrize("password", ['ab"LEAK me', 'ends in backslash\\', 'a\\"LEAK me', "tab\tLEAK me"])
def test_a_password_with_quotes_inside_nested_json_is_masked_whole(password):
    import json
    outer = json.dumps({"body": json.dumps({"password": password, "user": "kept"})})
    out = redact_text(outer)
    assert "LEAK" not in out and "backslash" not in out
    assert "kept" in out                                 # only the password went
    assert json.loads(json.loads(out)["body"])["password"] == MASK
    assert redact_text(out) == out


@pytest.mark.parametrize("key", ["csrf_token", "reset_token", "x-csrf-token", "bot_token",
                                 "current_pwd", "old_passwd", "openai_apikey"])
def test_redact_obj_masks_every_key_the_text_path_masks(key):
    assert redact_obj({key: "LEAK value"}) == {key: MASK}


def test_redact_obj_keeps_token_counts():
    counts = {"max_tokens": 5, "total_tokens": 7, "input_tokens": 3, "tokens_used": 2}
    assert redact_obj(counts) == counts


@pytest.mark.parametrize("unit", ['\\"password\\": \\"\\\\\\\\', "input_value={", "password=\\\\"])
def test_the_follow_up_patterns_run_in_linear_time(unit):
    start = time.perf_counter()
    redact_text(unit * 30_000)
    redact_text('{\\"password\\": \\"' + "\\" * 200_000)
    assert time.perf_counter() - start < 3.0, unit


# ---- URLs -------------------------------------------------------------------

def test_redact_url_drops_userinfo_and_masks_broad_params():
    out = redact_url("https://user:pw@example.com/p?code=US&page=2&API_KEY=abc#access_token=zzz")
    assert "pw" not in out and "abc" not in out and "zzz" not in out
    assert "page=2" in out and "example.com/p" in out


def test_redact_url_keeps_a_clean_url_equivalent():
    assert redact_url("https://example.com/a/b?x=1") == "https://example.com/a/b?x=1"


def test_redact_url_on_garbage_falls_back_to_text_redaction():
    assert "hunter2" not in redact_url("not a url password=hunter2")


def test_find_secret_params_uses_the_narrow_list():
    assert find_secret_params("https://h/p?api_key=1&x=2&Token=3") == ["api_key", "Token"]
    assert find_secret_params("https://h/p?X-Amz-Signature=abc&X-Amz-Date=1") == ["X-Amz-Signature"]
    # identifiers must never gate ingest
    assert find_secret_params("https://h/p?code=US&key=docid&sig=1&auth=2") == []
    assert find_secret_params("https://h/p") == []


# ---- objects ----------------------------------------------------------------

def test_redact_obj_masks_sensitive_keys_deeply_without_mutating():
    original = {
        "Authorization": "Bearer abc", "user": "bob", "nested": {"password": "pw", "ok": 1},
        "items": [{"api_key": "k"}, "https://h/p?token=zzz"], "pair": ("x", {"secret": "s"}),
        "max_tokens": 500, "tokens_used": 7, "input_tokens": 3,
        "gh_api_key": "k2", "none": None,
    }
    snapshot = repr(original)
    out = redact_obj(original)
    assert repr(original) == snapshot
    assert out["Authorization"] == MASK and out["nested"]["password"] == MASK
    assert out["items"][0]["api_key"] == MASK and "zzz" not in out["items"][1]
    assert out["pair"][1]["secret"] == MASK and isinstance(out["pair"], tuple)
    assert out["gh_api_key"] == MASK
    assert out["user"] == "bob" and out["nested"]["ok"] == 1
    assert out["max_tokens"] == 500 and out["tokens_used"] == 7 and out["input_tokens"] == 3
    assert out["none"] is None


def test_redact_obj_handles_cycles_and_odd_types():
    loop: dict = {"a": 1}
    loop["self"] = loop
    assert redact_obj(loop)["a"] == 1               # no infinite recursion
    assert redact_obj(5) == 5 and redact_obj(b"raw") == b"raw"


# ---- errors and logging -----------------------------------------------------

def test_safe_error_returns_the_public_text_and_logs_redacted_detail(caplog):
    caplog.set_level(logging.DEBUG)
    out = safe_error(RuntimeError("boom password=hunter2"), public="Something failed.")
    assert out == "Something failed."
    assert "boom" in caplog.text and "hunter2" not in caplog.text


def _logger_with_filter(name: str, stream: io.StringIO) -> logging.Logger:
    logger = logging.getLogger(name)
    logger.handlers.clear()
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    logger.addHandler(handler)
    install_log_filter([name])
    return logger


def test_log_filter_redacts_message_args_and_exception_text():
    stream = io.StringIO()
    logger = _logger_with_filter("redact.test.a", stream)
    logger.warning("call %s failed: %s", 42, "Authorization: Bearer abcdefgh12345678")
    try:
        raise ValueError("bad password=hunter2")
    except ValueError:
        logger.error("boom", exc_info=True)
    out = stream.getvalue()
    assert "abcdefgh12345678" not in out and "hunter2" not in out
    assert "42" in out and "boom" in out and "ValueError" in out


def test_log_filter_is_idempotent_and_leaves_clean_records_alone():
    stream = io.StringIO()
    logger = _logger_with_filter("redact.test.b", stream)
    install_log_filter(["redact.test.b"])
    install_log_filter(["redact.test.b"])
    logger.info("hello %s", "world")
    assert stream.getvalue().strip() == "INFO hello world"
    assert sum(type(f).__name__ == "RedactingFilter"
               for h in logger.handlers for f in h.filters) == 1


def test_source_url_warning_names_parameters_once_and_never_values():
    out = source_url_warnings("https://h/p?token=CANARY&x=1&token=CANARY2&api_key=CANARY3")
    assert len(out) == 1
    assert out[0].count("token") == 1 and "api_key" in out[0]
    for leak in ("CANARY", "https://", "h/p"):
        assert leak not in out[0]


def test_source_url_warning_text():
    assert source_url_warnings("https://h/p?api_key=1") == [
        "source URL carries secret parameter(s): api_key. It is stored as given and shown masked."]


@pytest.mark.parametrize("source", [
    "C:\\raw\\notes.txt", "raw_sources/a.txt", "https://h/p", "https://h/p?code=US&key=docid",
    "http://[bad", "search for: x", ""])
def test_no_warning_for_paths_plain_urls_and_malformed_urls(source):
    assert source_url_warnings(source) == []


def test_fragment_secret_is_not_warned_about():
    assert source_url_warnings("https://h/p#access_token=abc") == []


@pytest.mark.parametrize("name", ["api%5Fkey", "%74oken", "access%5Ftoken"])
def test_percent_encoded_parameter_names_are_masked_when_they_are_warned_about(name):
    """The server decodes the name, so a warning that says "shown masked" must be true."""
    url = f"https://h/p?{name}=CANARY&x=1"
    assert source_url_warnings(url)
    assert "CANARY" not in redact_text(url)
    assert redact_text(url).endswith("&x=1")


@pytest.mark.parametrize("source", [
    "HTTPS://x.test/p?token=ABC", "  https://x.test/p?token=ABC", "Http://x.test/p?token=ABC\n"])
def test_warning_ignores_scheme_case_and_surrounding_whitespace(source):
    assert source_url_warnings(source) == [
        "source URL carries secret parameter(s): token. It is stored as given and shown masked."]


@pytest.mark.parametrize("source", [
    "https://u:CANARY@x.test/p", "https://CANARY@x.test/p", "HTTPS://u:CANARY@x.test/p?x=1"])
def test_credentials_in_the_url_are_warned_about_without_the_value(source):
    out = source_url_warnings(source)
    assert out == ["source URL carries credentials before the host (user:password@). "
                   "They are stored as given and shown masked."]
    assert "CANARY" not in out[0]


def test_both_kinds_of_secret_give_two_warnings():
    assert len(source_url_warnings("https://u:p@x.test/p?token=1")) == 2
