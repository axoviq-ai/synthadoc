# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""Problems using a server. No message ever contains the API key."""


class SynthadocError(Exception):
    """Base of every error this package raises."""


class ConfigurationError(SynthadocError):
    """The client was given something it cannot use."""


class ConnectionFailed(SynthadocError):
    """The server could not be reached, or its certificate was not trusted."""


class ResponseTimeout(SynthadocError):
    """The server was reached but did not answer in time. It may still act on the request."""


class AuthNotEnabled(SynthadocError):
    """The server has sign-in turned off, so keys and roles are not enforced."""


class KeyRejected(SynthadocError):
    """The server did not accept the key."""


class PermissionDenied(SynthadocError):
    """The key is valid but may not do this."""


class ServerTooOld(SynthadocError):
    """The server does not have the feature that was asked for."""


class ApiError(SynthadocError):
    """The server answered with an error not covered above. ``status`` is the HTTP status."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


class JobTimeout(SynthadocError):
    """The job had not finished in time. It is still running; wait for ``job_id`` again."""

    def __init__(self, message: str, job_id: str):
        super().__init__(message)
        self.job_id = job_id
