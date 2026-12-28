# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""Python client for a Synthadoc server. Talks HTTPS with an API key, nothing else."""
from synthadoc_sdk.client import SynthadocClient
from synthadoc_sdk.errors import (ApiError, AuthNotEnabled, ConfigurationError, ConnectionFailed,
                                  JobTimeout, KeyRejected, PermissionDenied, ResponseTimeout,
                                  ServerTooOld, SynthadocError)
from synthadoc_sdk.models import Access, Answer, Job, JobStatus, ReviewPage

__version__ = "1.6.0"

__all__ = ["Access", "Answer", "ApiError", "AuthNotEnabled", "ConfigurationError", "ConnectionFailed",
           "Job", "JobStatus", "JobTimeout", "KeyRejected", "PermissionDenied", "ReviewPage",
           "ResponseTimeout", "ServerTooOld", "SynthadocClient", "SynthadocError"]
