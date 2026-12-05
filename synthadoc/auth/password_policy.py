# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""What a password must be: long enough, not the user's name, not a guessable pattern and
not a common password. Optionally also upper, lower, digit and symbol.

Length and the common-password check do the work; the composition rules exist for sites
whose auditors ask for them. A refusal names the rule, never the password.
"""
from __future__ import annotations

from functools import lru_cache
from importlib import resources

from synthadoc.auth.passwords import normalise

RULES = ("length", "complexity")
MIN_LENGTH, MAX_LENGTH = 12, 128

_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm", "1234567890", "1qaz2wsx3edc")
_WALKS = tuple(row for r in _ROWS for row in (r, r[::-1]))
_WALK_MIN = 8
_RUN_MIN = 8
_LEET = str.maketrans({"@": "a", "4": "a", "3": "e", "1": "i", "0": "o", "$": "s", "5": "s",
                       "7": "t", "!": "i"})


def describe_rules(rules: str = "length") -> str:
    """The rules in plain words, for a person about to choose a password. Built from the
    same limits ``validate_password`` checks, so the two cannot drift apart. Shown by the CLI
    before it asks; a web screen can show the same text."""
    if rules not in RULES:
        raise ValueError(f"Unknown password rules: {rules!r}. Choose from {', '.join(RULES)}.")
    text = (f"Choose a password of {MIN_LENGTH} to {MAX_LENGTH} characters; a passphrase of "
            "several unrelated words works well.\n"
            "It must not contain the user name, be a repeated pattern or a keyboard row, "
            "or be a common password.")
    if rules == "complexity":
        text += ("\nIt must also contain an uppercase letter, a lowercase letter, a digit "
                 "and a symbol.")
    return text


class PolicyError(ValueError):
    """A password the policy refuses. ``rule`` is ``short``, ``long``, ``username``,
    ``encoding``, ``repetitive``, ``common`` or ``complexity``; the message is safe to show."""

    def __init__(self, rule: str, message: str) -> None:
        super().__init__(message)
        self.rule = rule


@lru_cache(maxsize=1)
def common_passwords() -> frozenset[str]:
    text = resources.files("synthadoc.auth").joinpath("data/common_passwords.txt").read_text(
        encoding="utf-8")
    return frozenset(line for line in text.splitlines() if line)


def _is_repetitive(p: str) -> bool:
    lowered = p.lower()
    n = len(lowered)
    for period in range(1, 5):
        if lowered == (lowered[:period] * (n // period + 1))[:n]:
            return True
    for walk in _WALKS:
        if any(walk[i:i + _WALK_MIN] in lowered for i in range(len(walk) - _WALK_MIN + 1)):
            return True
    run, step = 1, 0
    for before, after in zip(lowered, lowered[1:]):
        delta = ord(after) - ord(before)
        run = run + 1 if delta in (1, -1) and (run == 1 or delta == step) else 1
        step = delta if run > 1 else 0
        if run >= _RUN_MIN:
            return True
    return False


def _strip_tail(text: str) -> str:
    end = len(text)
    while end and not text[end - 1].isalpha():
        end -= 1
    return text[:end]


def _is_common(p: str) -> bool:
    lowered = p.lower()
    words = common_passwords()
    candidates = {lowered, lowered.translate(_LEET), _strip_tail(lowered),
                  _strip_tail(lowered).translate(_LEET), _strip_tail(lowered.translate(_LEET))}
    return any(len(c) >= 4 and c in words for c in candidates)


def validate_password(password: str, username: str, *, rules: str = "length") -> None:
    """Return quietly for an acceptable password, else raise ``PolicyError``."""
    if rules not in RULES:
        raise ValueError(f"Unknown password rules: {rules!r}. Choose from {', '.join(RULES)}.")
    p = normalise(password)
    if len(p) < MIN_LENGTH:
        raise PolicyError("short", f"The password is too short: use at least {MIN_LENGTH} characters.")
    if len(p) > MAX_LENGTH:
        raise PolicyError("long", f"The password is too long: use at most {MAX_LENGTH} characters.")
    try:
        p.encode("utf-8")
    except UnicodeEncodeError:               # e.g. a lone surrogate sent in JSON
        raise PolicyError("encoding", "The password contains characters that cannot be stored; "
                                      "use ordinary text.") from None
    name = normalise(username).lower()
    if name and (name in p.lower() if len(name) >= 3 else name == p.lower()):
        raise PolicyError("username", "The password must not contain the user name.")
    if _is_repetitive(p):
        raise PolicyError("repetitive",
                          "The password is a repeated pattern, a run of consecutive characters "
                          "or a keyboard row. Use a longer phrase.")
    if _is_common(p):
        raise PolicyError("common", "The password is too common or too easy to guess. "
                                    "Use a longer phrase of unrelated words.")
    if rules == "complexity":
        missing = [label for label, present in (
            ("an uppercase letter", any(c.isupper() for c in p)),
            ("a lowercase letter", any(c.islower() for c in p)),
            ("a digit", any(c.isdigit() for c in p)),
            ("a symbol", any(not c.isalnum() and not c.isspace() for c in p)),
        ) if not present]
        if missing:
            raise PolicyError("complexity", "The password must also contain " + ", ".join(missing) + ".")
