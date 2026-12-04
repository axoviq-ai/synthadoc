# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The sign-in session token, the CSRF token derived from it, and the cookie name."""
from __future__ import annotations

import re

from synthadoc.auth import session_token as st


def test_a_generated_token_has_the_documented_shape():
    made = st.generate_session()
    assert re.fullmatch(r"sds_[0-9a-f]{12}_[0-9a-f]{64}", made.token)
    assert made.token == f"sds_{made.session_id}_{made.secret}"
    assert st.generate_session().token != made.token


def test_parse_round_trips_and_refuses_everything_else():
    made = st.generate_session()
    assert st.parse_session_token(made.token) == (made.session_id, made.secret)
    assert st.parse_session_token(f"  {made.token}\n") == (made.session_id, made.secret)
    sid, secret = "0123456789ab", "f" * 64
    for bad in (None, 5, b"sds_x", "", "sds", f"sd_{sid}_{secret}", f"sds_{sid}_{secret[:-1]}",
                f"sds_{sid[:-1]}_{secret}", f"sds_{sid.upper()}_{secret}", f"sds_{sid}_{secret.upper()}",
                f"sds_{sid}_{secret}_extra", f"sds_{sid}"):
        assert st.parse_session_token(bad) is None, bad


def test_the_stored_hash_is_not_the_secret():
    made = st.generate_session()
    assert made.secret_hash == st.hash_secret(made.secret)
    assert len(made.secret_hash) == 64 and made.secret_hash != made.secret


def test_the_csrf_token_is_stable_per_secret_and_not_derivable_from_what_is_stored():
    a, b = st.generate_session(), st.generate_session()
    assert st.csrf_token(a.secret) == st.csrf_token(a.secret)
    assert st.csrf_token(a.secret) != st.csrf_token(b.secret)
    token = st.csrf_token(a.secret)
    assert re.fullmatch(r"[0-9a-f]{64}", token)
    assert token not in (a.secret, a.secret_hash, a.session_id)


def test_cookie_names_differ_per_wiki_and_keep_only_safe_characters():
    assert st.cookie_name("abc-123") == "synthadoc_sid_abc-123"
    assert st.cookie_name("abc-123") != st.cookie_name("abc-124")
    name = st.cookie_name("a b;c=d,e\r\nf")
    assert name.startswith("synthadoc_sid_")
    assert not set(" ;=,\r\n\t") & set(name)
