# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
from __future__ import annotations

import pytest
from typer.testing import CliRunner

from synthadoc.auth.store import AuthStore
from synthadoc.cli.main import app

runner = CliRunner()
GOOD = "correct horse battery staple"
OTHER = "tangerine velocity harbour lamp"


@pytest.fixture
def env(tmp_path, monkeypatch):
    home, wiki = tmp_path / "home", tmp_path / "wiki"
    (wiki / "wiki").mkdir(parents=True)               # what makes a folder a wiki
    monkeypatch.setenv("SYNTHADOC_HOME", str(home))
    return wiki


def run(wiki, *args, input=None):
    return runner.invoke(app, [*args, "-w", str(wiki)], input=input)


def store_of(wiki):
    return AuthStore.open(wiki, create=False)


def add(wiki, name="alice", role="viewer", password=GOOD):
    result = run(wiki, "user", "add", "--name", name, "--role", role, input=f"{password}\n{password}\n")
    assert result.exit_code == 0, result.output
    return result


def test_add_prompts_twice_and_stores_a_verifiable_user(env):
    result = add(env, role="operator")
    assert "alice" in result.output and "operator" in result.output
    user = store_of(env).verify_user("alice", GOOD)
    assert user is not None and user.role == "operator"


def test_a_weak_password_at_the_prompt_names_the_rule_and_asks_again(env):
    result = run(env, "user", "add", "--name", "alice", "--role", "viewer",
                 input=f"short\n{GOOD}\n{GOOD}\n")
    assert result.exit_code == 0, result.output
    assert "too short" in result.output and "12" in result.output
    assert store_of(env).verify_user("alice", GOOD) is not None


def test_three_weak_answers_exit_with_an_error_and_store_nothing(env):
    result = run(env, "user", "add", "--name", "alice", "--role", "viewer", input="a\nb\nc\n")
    assert result.exit_code == 1
    assert result.output.count("too short") == 3
    store = store_of(env)
    assert store is None or store.list_users() == []


def test_a_mismatched_confirmation_asks_again(env):
    result = run(env, "user", "add", "--name", "alice", "--role", "viewer",
                 input=f"{GOOD}\n{OTHER}\n{GOOD}\n{GOOD}\n")
    assert result.exit_code == 0, result.output
    assert "do not match" in result.output.lower()
    assert store_of(env).verify_user("alice", GOOD) is not None


def test_password_stdin_accepts_a_good_password_and_refuses_a_weak_one_at_once(env):
    good = run(env, "user", "add", "--name", "alice", "--role", "viewer", "--password-stdin",
               input=f"{GOOD}\n")
    assert good.exit_code == 0, good.output
    weak = run(env, "user", "add", "--name", "bob", "--role", "viewer", "--password-stdin",
               input="short\n")
    assert weak.exit_code == 1 and "too short" in weak.output
    assert [u.username for u in store_of(env).list_users()] == ["alice"]
    empty = run(env, "user", "add", "--name", "carol", "--role", "viewer", "--password-stdin", input="")
    assert empty.exit_code == 1


def test_there_is_no_password_option(env):
    result = run(env, "user", "add", "--name", "alice", "--role", "viewer", "--password", GOOD)
    assert result.exit_code == 2
    assert GOOD not in result.output or "No such option" in result.output
    store = store_of(env)
    assert store is None or store.list_users() == []


def test_the_complexity_setting_from_the_wiki_config_is_applied(env):
    config = env / ".synthadoc" / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('[auth]\npassword_rules = "complexity"\n', encoding="utf-8")
    weak = run(env, "user", "add", "--name", "alice", "--role", "viewer", "--password-stdin",
               input=f"{GOOD}\n")
    assert weak.exit_code == 1 and "uppercase" in weak.output
    strong = run(env, "user", "add", "--name", "alice", "--role", "viewer", "--password-stdin",
                 input="Correct horse 7 battery!\n")
    assert strong.exit_code == 0, strong.output


def test_passwd_changes_the_password_and_the_old_one_stops_working(env):
    add(env)
    result = run(env, "user", "passwd", "alice", input=f"{OTHER}\n{OTHER}\n")
    assert result.exit_code == 0, result.output
    store = store_of(env)
    assert store.verify_user("alice", GOOD) is None and store.verify_user("alice", OTHER)


def test_disable_enable_role_and_list(env):
    add(env, "alice", "viewer")
    add(env, "bob", "admin")
    assert run(env, "user", "disable", "alice").exit_code == 0
    listing = run(env, "user", "list").output
    assert "bob" in listing and "alice" not in listing          # disabled users need --all
    shown = run(env, "user", "list", "--all").output
    assert "alice" in shown and "disabled" in shown and "bob" in shown and "admin" in shown
    assert "$argon2" not in shown and "$scrypt" not in shown
    assert store_of(env).verify_user("alice", GOOD) is None
    assert run(env, "user", "enable", "alice").exit_code == 0
    assert store_of(env).verify_user("alice", GOOD) is not None
    assert run(env, "user", "role", "alice", "operator").exit_code == 0
    assert store_of(env).get_user("alice").role == "operator"
    again = run(env, "user", "enable", "alice")
    assert "Already" in again.output


def test_list_with_no_users(env):
    assert "No users" in run(env, "user", "list").output


def test_unknown_user_unknown_role_and_duplicate_name_are_clean_errors(env):
    add(env)
    for args in (("passwd", "nobody"), ("disable", "nobody"), ("enable", "nobody"),
                 ("role", "nobody", "admin")):
        result = run(env, "user", *args, input=f"{OTHER}\n{OTHER}\n")
        assert result.exit_code == 1 and "No user matches" in result.output, args
    assert run(env, "user", "role", "alice", "boss").exit_code in (1, 2)
    assert run(env, "user", "add", "--name", "alice", "--role", "viewer",
               input=f"{OTHER}\n{OTHER}\n").exit_code == 1
    assert run(env, "user", "add", "--name", "bad name", "--role", "viewer", "--password-stdin",
               input=f"{OTHER}\n").exit_code in (1, 2)


def test_removing_the_last_enabled_admin_prints_a_note_but_succeeds(env):
    add(env, "alice", "admin")
    assert "no enabled admin user" in run(env, "user", "role", "alice", "viewer").output.lower()
    run(env, "user", "role", "alice", "admin")
    note = run(env, "user", "disable", "alice").output
    assert "no enabled admin user" in note.lower()
    assert "synthadoc user enable" in note and "synthadoc user role" in note and "synthadoc user add" in note
    assert "passwd" not in note.split("Note:")[-1]       # a password change does not restore an admin
    add(env, "bob", "admin")
    run(env, "user", "enable", "alice")
    assert "no enabled admin user" not in run(env, "user", "disable", "alice").output.lower()


def test_no_command_prints_the_password(env):
    outputs = [
        add(env).output,
        run(env, "user", "add", "--name", "bob", "--role", "viewer", input=f"{OTHER}\n{GOOD}\n{GOOD}\n{GOOD}\n").output,
        run(env, "user", "passwd", "alice", input="short\n"+OTHER+"\n"+OTHER+"\n").output,
        run(env, "user", "list", "--all").output,
    ]
    for text in outputs:
        assert GOOD not in text and OTHER not in text


def test_the_user_group_is_hidden_from_help_but_runs(env):
    assert "Manage users" not in runner.invoke(app, ["--help"]).output
    help_text = runner.invoke(app, ["user", "--help"]).output
    for command in ("add", "passwd", "disable", "enable", "role", "list"):
        assert command in help_text


def test_temporary_marks_the_account_and_says_so(env):
    result = run(env, "user", "add", "--name", "bob", "--role", "viewer", "--temporary",
                 "--password-stdin", input=f"{GOOD}\n")
    assert result.exit_code == 0, result.output
    assert "temporary" in result.output.lower() and "change" in result.output.lower()
    assert store_of(env).get_user("bob").must_change_password is True
    assert GOOD not in result.output


def test_without_temporary_the_password_is_permanent(env):
    add(env, "alice")
    assert store_of(env).get_user("alice").must_change_password is False
    row = next(line for line in run(env, "user", "list").output.splitlines() if "alice" in line)
    assert "temporary" not in row


def test_passwd_temporary_sets_the_flag_and_a_plain_passwd_clears_it(env):
    add(env, "alice")
    run(env, "user", "passwd", "alice", "--temporary", "--password-stdin", input=f"{OTHER}\n")
    assert store_of(env).get_user("alice").must_change_password is True
    row = next(line for line in run(env, "user", "list").output.splitlines() if "alice" in line)
    assert "temporary" in row
    run(env, "user", "passwd", "alice", "--password-stdin", input=f"{GOOD}\n")
    assert store_of(env).get_user("alice").must_change_password is False


def test_the_last_admin_note_counts_admin_keys_too(env):
    add(env, "alice", "admin")
    assert run(env, "key", "create", "--name", "ops", "--role", "admin").exit_code == 0
    disabled = run(env, "user", "disable", "alice").output.lower()
    assert "no enabled admin" not in disabled          # an admin key is still there


def test_revoking_the_last_admin_key_does_not_warn_while_an_admin_user_exists(env):
    add(env, "alice", "admin")
    run(env, "key", "create", "--name", "ops", "--role", "admin")
    assert "no active admin" not in run(env, "key", "revoke", "ops").output.lower()
    add(env, "bob", "viewer")
    run(env, "user", "disable", "alice")
    run(env, "key", "create", "--name", "ops2", "--role", "admin")
    assert "no active admin" in run(env, "key", "revoke", "ops2").output.lower()   # none left at all


def test_the_prompts_say_which_user_and_whether_the_password_is_new(env):
    created = run(env, "user", "add", "--name", "alice", "--role", "viewer", input=f"{GOOD}\n{GOOD}\n")
    assert "Password for alice" in created.output and "Repeat the password" in created.output
    changed = run(env, "user", "passwd", "alice", input=f"{OTHER}\n{OTHER}\n")
    assert "New password for alice" in changed.output
    assert "Repeat the new password" in changed.output
    assert GOOD not in changed.output and OTHER not in changed.output


def test_the_rules_are_shown_once_before_the_first_prompt(env):
    result = run(env, "user", "add", "--name", "alice", "--role", "viewer",
                 input=f"short\n{GOOD}\n{GOOD}\n")
    assert result.exit_code == 0, result.output
    out = result.output
    assert "12 to 128 characters" in out and "uppercase" not in out
    assert out.index("12 to 128 characters") < out.index("Password for alice")
    assert out.count("12 to 128 characters") == 1           # a retry does not repeat it
    assert GOOD not in out


def test_a_reset_and_a_temporary_password_show_the_rules_too(env):
    add(env)
    changed = run(env, "user", "passwd", "alice", input=f"{OTHER}\n{OTHER}\n")
    assert "12 to 128 characters" in changed.output
    temporary = run(env, "user", "passwd", "alice", "--temporary", input=f"{GOOD}\n{GOOD}\n")
    assert "12 to 128 characters" in temporary.output
    made = run(env, "user", "add", "--name", "bob", "--role", "viewer", "--temporary",
               input=f"{OTHER}\n{OTHER}\n")
    assert "12 to 128 characters" in made.output


def test_the_complexity_rules_are_shown_only_when_the_wiki_asks_for_them(env):
    config = env / ".synthadoc" / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('[auth]\npassword_rules = "complexity"\n', encoding="utf-8")
    strong = "Correct horse 7 battery!"
    result = run(env, "user", "add", "--name", "alice", "--role", "viewer",
                 input=f"{strong}\n{strong}\n")
    assert result.exit_code == 0, result.output
    assert "uppercase" in result.output and "symbol" in result.output


def test_no_hint_is_printed_when_the_password_comes_from_standard_input(env):
    result = run(env, "user", "add", "--name", "alice", "--role", "viewer", "--password-stdin",
                 input=f"{GOOD}\n")
    assert result.exit_code == 0, result.output
    assert "12 to 128 characters" not in result.output
    refused = run(env, "user", "add", "--name", "bob", "--role", "viewer", "--password-stdin",
                  input="short\n")
    assert refused.exit_code == 1 and "too short" in refused.output
    assert "12 to 128 characters" not in refused.output
