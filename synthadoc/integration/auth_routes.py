# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""``/auth/login``, ``/auth/logout``, ``/auth/me`` and ``/auth/password``.

* The bodies are read and checked here, **not** through a request model: a model's ``422``
  answer repeats the offending input, which for these routes is a password.
* Everything that reads the database or hashes a password runs on the session
  authenticator's bounded pool, so a flood of sign-ins cannot starve the server.
* One answer for every sign-in failure, and nothing echoes what was sent.
* While ``[auth] enforce`` is off every route answers ``409``: a console that tries to
  sign in is told why, and nothing else about the server changes.
"""
from __future__ import annotations

import json
import asyncio
import logging
from typing import Awaitable, Callable, Iterable, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from synthadoc.auth import keys, passwords
from synthadoc.auth.authenticator import AuthUnavailable, SessionAuthenticator
from synthadoc.auth.csrf import public_post_refusal
from synthadoc.auth.middleware import _Quiet
from synthadoc.auth.password_policy import PolicyError
from synthadoc.auth.principal import principal_of
from synthadoc.auth.session_token import cookie_name, csrf_token, parse_session_token
from synthadoc.auth.audit_mirror import SignInAuditGate
from synthadoc.auth.throttle import SignInThrottle
from synthadoc.auth.transport import (bounded_text, client_address, request_is_https,
                                      sign_in_transport_ok)

logger = logging.getLogger(__name__)

_MAX_BODY_BYTES = 64 * 1024
_MAX_NAME_CHARS, _MAX_PASSWORD_CHARS = 128, 1024
# A stored password is at most 128 characters after normalisation, which can halve the length
# of what was typed (composed accents), so no current password is longer than 256 as sent.
_MAX_CURRENT_PASSWORD_CHARS = 256
_NO_STORE = {"Cache-Control": "no-store"}

FORBIDDEN = {"detail": "Forbidden"}
NOT_ENABLED = {"detail": "Sign-in is not enabled"}
INVALID_REQUEST = {"detail": "Invalid request"}
INVALID_LOGIN = {"detail": "Invalid user name or password"}
UNAVAILABLE = {"detail": "Sign-in unavailable"}
TOO_MANY = {"detail": "Too many attempts; try again later"}
NEEDS_HTTPS = {"detail": "Sign-in needs HTTPS or a connection from this machine"}


class _TooLarge(Exception):
    pass


def _json(status: int, content: dict, headers: Optional[dict] = None) -> JSONResponse:
    return JSONResponse(content, status_code=status, headers={**_NO_STORE, **(headers or {})})


async def _read_object(request: Request) -> Optional[dict]:
    """The JSON object in the body (at most 64 KiB), or ``None`` when it is not one."""
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > _MAX_BODY_BYTES:
            raise _TooLarge
    try:
        data = json.loads(bytes(body))
    except ValueError:                                   # includes bad UTF-8 and bad JSON
        return None
    return data if isinstance(data, dict) else None


def _strings(data: Optional[dict], *names: str) -> Optional[tuple[str, ...]]:
    """The named fields as strings within the size limits, or ``None``."""
    if data is None:
        return None
    values = []
    for name in names:
        value = data.get(name)
        limit = (_MAX_NAME_CHARS if name == "username"
                 else _MAX_CURRENT_PASSWORD_CHARS if name == "current_password" else _MAX_PASSWORD_CHARS)
        if not isinstance(value, str) or not value or len(value) > limit:
            return None
        values.append(value)
    return tuple(values)


def _encodable(text: str) -> bool:
    """False for a string with a lone surrogate, which JSON can carry but a database or a
    log cannot store: such a name is simply not a user, and gets the ordinary refusal."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _shown(username: str) -> str:
    """A user name for the log, only if it is a plain name (anything else could forge a line)."""
    try:
        return keys.validate_name(username)
    except ValueError:
        return "<invalid>"


async def _wait(seconds: float) -> None:
    await asyncio.sleep(seconds)


def register_auth_routes(app: FastAPI, *, enforce: bool, session_auth: Optional[SessionAuthenticator],
                         throttle: SignInThrottle, password_rules: str,
                         proxy_names: Iterable[str] = (), allow_plain_http: bool = False,
                         audit: Optional[Callable[[str, dict, Optional[str]], Awaitable[None]]] = None
                         ) -> None:
    """*audit(event, metadata, actor)* writes a row to the wiki audit log; it may fail
    silently. Passwords are never sent to it."""
    proxy_names = tuple(proxy_names)
    failed = _Quiet(logging.INFO)
    failure_gate = SignInAuditGate()
    closers: set = set()                              # tasks that write an hour's total when it ends

    async def close_hour_later() -> None:
        """Write how many failures the hour left out once it is over, even if no failure
        follows to trigger it."""
        await _wait(failure_gate.seconds_left())
        count = failure_gate.close_if_over()
        if count:
            await record("signin_failed_suppressed", {"count": count, "final": True}, None)

    async def record(event: str, metadata: dict, actor: Optional[str]) -> None:
        if audit is None:
            return
        try:
            await audit(event, metadata, actor)
        except Exception as exc:                      # noqa: BLE001 - an audit row never fails a sign-in
            logger.warning("could not write the %s audit row: %s", event, exc)

    def disabled() -> bool:
        return not enforce or session_auth is None

    def address_of(request: Request) -> Optional[str]:
        return client_address(request.scope, proxy_names=proxy_names)

    def session_response(request: Request, user, token: str, wiki_id: str) -> JSONResponse:
        parsed = parse_session_token(token)
        response = _json(200, {
            "user": {"name": user.username, "role": user.role,
                     "scopes": sorted(keys.ROLE_SCOPES[user.role]),
                     "must_change_password": user.must_change_password},
            "csrf_token": csrf_token(parsed[1]),
        })
        response.set_cookie(cookie_name(wiki_id), token, httponly=True, samesite="strict",
                            secure=request_is_https(request.scope, proxy_names=proxy_names), path="/")
        return response

    async def read_fields(request: Request, *names: str):
        try:
            return _strings(await _read_object(request), *names), None
        except _TooLarge:
            return None, _json(413, {"detail": "Request too large"})

    @app.post("/auth/login", include_in_schema=False)
    async def login(request: Request):
        if disabled():
            return _json(409, NOT_ENABLED)
        if not sign_in_transport_ok(request.scope, proxy_names=proxy_names,
                                    allow_plain_http=allow_plain_http):
            return _json(403, NEEDS_HTTPS)
        if public_post_refusal(request.scope, proxy_names=proxy_names) is not None:
            failed("sign-in refused: request from another origin (%s)",
                   bounded_text(address_of(request)))
            return _json(403, FORBIDDEN)
        if not request.headers.get("content-type", "").split(";")[0].strip().lower() == "application/json":
            return _json(415, {"detail": "Content-Type must be application/json"})
        fields, refused = await read_fields(request, "username", "password")
        if refused is not None:
            return refused
        if fields is None:
            return _json(400, INVALID_REQUEST)
        username, password = fields
        address = address_of(request)
        wait = throttle.begin(username, address)      # reserves the attempt as a failure
        if wait:
            return _json(429, TOO_MANY, {"Retry-After": str(wait)})

        def work():
            current = session_auth.store_now()
            if current is None:                          # no user was ever made: same work, same answer
                passwords.verify_dummy(password)
                return "bad", None, None, None
            wiki_id, store = current
            user = store.verify_user(username, password)
            if user is None:
                return "bad", None, None, None
            presented = request.cookies.get(cookie_name(wiki_id))
            old = store.verify_session(presented) if presented else None
            if old is not None:                          # rotate: the cookie we were sent ends here
                store.end_session(old[0].session_id)
            token, _record = store.create_session(user.user_id, address)
            return "ok", user, token, wiki_id

        try:
            if _encodable(username):
                outcome, user, token, wiki_id = await session_auth.run_blocking(work)
            else:
                outcome, user, token, wiki_id = "bad", None, None, None
        except (passwords.AlgorithmUnavailable, AuthUnavailable) as exc:
            logger.error("sign-in unavailable: %s", exc.__class__.__name__)
            throttle.release(username, address)           # not a wrong guess
            return _json(503, UNAVAILABLE)
        if outcome != "ok":
            failed("sign-in failed for %s from %s (%d failures for this name)", _shown(username),
                   bounded_text(address), throttle.account_failures(username))
            verdict = failure_gate.allow(bounded_text(address), _shown(username))
            carried = failure_gate.take_carried()
            if carried:                                # the real total of the hour that ended
                await record("signin_failed_suppressed", {"count": carried, "final": True}, None)
            if verdict == "row":
                await record("signin_failed",
                             {"name": _shown(username), "address": bounded_text(address)}, None)
            elif verdict == "suppressed":
                closer = asyncio.create_task(close_hour_later())
                closers.add(closer)
                closer.add_done_callback(closers.discard)
                await record("signin_failed_suppressed",
                             {"note": "further failed sign-ins this hour are counted, not recorded"},
                             None)
            return _json(401, INVALID_LOGIN)
        throttle.release(username, address)
        await record("signin_ok", {"address": bounded_text(address)}, f"user:{user.user_id}")
        return session_response(request, user, token, wiki_id)

    @app.post("/auth/logout", include_in_schema=False)
    async def logout(request: Request):
        if disabled():
            return _json(409, NOT_ENABLED)
        principal = principal_of(request.scope)
        if principal is None or principal.session_id is None:
            return _json(400, {"detail": "Not signed in with a session"})

        def work():
            current = session_auth.store_now()
            return current[1].end_session(principal.session_id) if current else False

        await session_auth.run_blocking(work)
        await record("signout", {}, f"user:{principal.id}")
        response = _json(200, {"ok": True})
        name = session_auth.cookie_name_now()
        if name:
            response.delete_cookie(name, path="/", httponly=True, samesite="strict",
                                   secure=request_is_https(request.scope, proxy_names=proxy_names))
        return response

    @app.get("/auth/me", include_in_schema=False)
    async def me(request: Request):
        if disabled():
            return _json(409, NOT_ENABLED)
        principal = principal_of(request.scope)
        if principal is None:
            return _json(401, {"detail": "Authentication required"})
        body = {"type": principal.type, "name": principal.name, "role": principal.role,
                "scopes": sorted(principal.scopes),
                "must_change_password": principal.must_change_password}
        if principal.session_id is not None:
            name = session_auth.cookie_name_now()
            parsed = parse_session_token(request.cookies.get(name)) if name else None
            if parsed is not None:
                body["csrf_token"] = csrf_token(parsed[1])
        return _json(200, body)

    @app.post("/auth/password", include_in_schema=False)
    async def change_password(request: Request):
        if disabled():
            return _json(409, NOT_ENABLED)
        principal = principal_of(request.scope)
        if principal is None or principal.type != "user" or principal.session_id is None:
            return _json(400, {"detail": "Only signed-in users have a password"})
        fields, refused = await read_fields(request, "current_password", "new_password")
        if refused is not None:
            return refused
        if fields is None:
            return _json(400, INVALID_REQUEST)
        current, new = fields
        address = address_of(request)
        wait = throttle.begin(principal.name, address)
        if wait:
            return _json(429, TOO_MANY, {"Retry-After": str(wait)})

        def work():
            found = session_auth.store_now()
            if found is None:
                return "gone", None, None, None
            wiki_id, store = found
            if store.verify_user(principal.name, current) is None:
                return "wrong", None, None, None
            if new == current:
                return "same", None, None, None
            try:
                store.set_password(principal.id, new, rules=password_rules,
                                   actor=f"user:{principal.id}", temporary=False)
            except PolicyError as exc:
                return "policy", str(exc), None, None
            # Every session of this user ended with the change; give this browser a fresh one.
            token, _record = store.create_session(principal.id, address)
            return "ok", store.get_user(principal.id), token, wiki_id

        try:
            outcome, user_or_message, token, wiki_id = await session_auth.run_blocking(work)
        except (passwords.AlgorithmUnavailable, AuthUnavailable) as exc:
            logger.error("password change unavailable: %s", exc.__class__.__name__)
            throttle.release(principal.name, address)
            return _json(503, UNAVAILABLE)
        if outcome == "wrong":                          # the reservation stands as the failure
            return _json(400, {"detail": "The current password is not correct"})
        throttle.release(principal.name, address)       # the current password was right
        if outcome == "same":
            return _json(400, {"detail": "The new password must be different from the current one"})
        if outcome == "policy":
            return _json(400, {"detail": user_or_message})
        if outcome != "ok":
            return _json(401, {"detail": "Authentication required"})
        return session_response(request, user_or_message, token, wiki_id)
