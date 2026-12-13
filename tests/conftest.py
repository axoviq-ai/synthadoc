# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
import asyncio
import os
import platform
import shutil
import sqlite3
import sys
import tempfile
import pytest
from pathlib import Path

# Tests create keys, users and registry entries: give them a Synthadoc home of their own,
# set before any synthadoc module is imported, and delete it when the run ends. Downloaded
# embedding models stay where they are.
USERS_HOME_ENV = os.environ.get("SYNTHADOC_HOME")  # tests/live/conftest.py puts it back
_real_home = Path(USERS_HOME_ENV or Path.home() / ".synthadoc")
os.environ.setdefault("FASTEMBED_CACHE_PATH", str(_real_home / "models"))
_test_home = tempfile.mkdtemp(prefix="synthadoc-test-home-")
os.environ["SYNTHADOC_HOME"] = _test_home


def pytest_unconfigure(config):
    shutil.rmtree(_test_home, ignore_errors=True)


def pytest_collection_modifyitems(config, items):
    """Auto-deselect tests whose platform marker does not match the current OS."""
    _sys = sys.platform  # "win32", "linux", "darwin"
    remaining, deselected = [], []
    for item in items:
        skip = (
            (item.get_closest_marker("windows") and _sys != "win32")
            or (item.get_closest_marker("linux") and _sys != "linux")
            or (item.get_closest_marker("macos") and _sys != "darwin")
            or (item.get_closest_marker("posix") and _sys == "win32")
        )
        (deselected if skip else remaining).append(item)
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = remaining

# Detect whether the MCP package is properly installed.  Forks whose
# pyproject.toml pre-dates the mcp dependency may have no mcp package, or an
# old one that lacks mcp.server.fastmcp.  We detect this once at import time
# so the autouse fixture below is zero-cost when mcp is present.
try:
    from mcp.server.fastmcp import FastMCP as _FastMCP  # noqa: F401
    _MCP_AVAILABLE = True
except ImportError:
    _MCP_AVAILABLE = False

# ProactorEventLoop (Windows IOCP) deadlocks with aiosqlite's worker thread
# under load — observed in test_cache_read_latency_p99 and concurrent-reader
# tests.  Force SelectorEventLoop for all async tests on Windows.
# WindowsSelectorEventLoopPolicy is deprecated in Python 3.14+ (removal in
# 3.16); suppress the DeprecationWarning so test output stays clean.
if platform.system() == "Windows":
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy()) # type: ignore


@pytest.fixture(autouse=True)
def _disable_mcp_when_unavailable(monkeypatch):
    """Force enable_mcp=False in create_app when mcp.server.fastmcp is absent.

    Non-MCP tests (HTTP API, routing, SSE, …) don't exercise the MCP mount
    and must not fail just because the mcp package is missing or stale.
    MCP-specific tests guard themselves with pytest.importorskip.
    """
    if _MCP_AVAILABLE:
        return
    try:
        import synthadoc.integration.http_server as _hs
    except ImportError:
        # Lean environment (the security-package CI job installs no server
        # dependencies): there is no create_app to patch.
        return
    _orig = _hs.create_app

    def _patched(wiki_root, *, enable_mcp=True, **kwargs):
        return _orig(wiki_root, enable_mcp=False, **kwargs)

    monkeypatch.setattr(_hs, "create_app", _patched)


@pytest.fixture
def link_to():
    """``link_to(link, target)``: make *link* point at the directory *target*, on any OS.

    A symlink where the OS lets this user make one (always on macOS/Linux; on Windows only
    with Developer Mode or elevation). Otherwise a directory junction, which Windows lets
    anyone make and which ``os.path.realpath`` resolves the same way, so a containment
    check that must refuse a link out of a folder is exercised either way instead of the
    test being skipped. Returns ``"symlink"`` or ``"junction"``.
    """
    def make(link: Path, target: Path) -> str:
        link, target = Path(link), Path(target)
        try:
            link.symlink_to(target, target_is_directory=True)
            return "symlink"
        except OSError:
            if sys.platform != "win32":
                raise
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
        return "junction"
    return make


@pytest.fixture
def tmp_wiki(tmp_path: Path) -> Path:
    """Minimal wiki root with all required subdirectories."""
    (tmp_path / "wiki").mkdir()
    (tmp_path / "raw_sources").mkdir()
    (tmp_path / "hooks").mkdir()
    (tmp_path / "skills").mkdir()
    sd = tmp_path / ".synthadoc"
    sd.mkdir()
    (sd / "logs").mkdir()
    # Pre-create DB files synchronously so they exist before the asyncio event loop
    # starts.  On Windows CI, sqlite3.connect() on a brand-new file triggers an AV
    # scan; creating them here (outside the event loop) prevents that scan from
    # blocking aiosqlite threads during app startup and timing out long test suites.
    # audit.db is included: tests that call _fetch_live_wiki_data and expect ""
    # still pass because the function returns "" for an empty (data-less) DB, the
    # same result as for a missing file.
    # embeddings.db is opened by HybridSearch in ingest-agent tests; pre-creating it
    # here prevents the same AV-scan delay from timing out those async tests.
    for _db in ("jobs.db", "cache.db", "audit.db", "embeddings.db"):
        with sqlite3.connect(sd / _db):
            pass
    return tmp_path


@pytest.fixture
async def cache(tmp_wiki: Path):
    """CacheManager bound to tmp_wiki, auto-closed after each test."""
    from synthadoc.core.cache import CacheManager
    c = CacheManager(tmp_wiki / ".synthadoc" / "cache.db")
    await c.init()
    yield c
    await c.close()


@pytest.fixture
def fake_public_dns(monkeypatch):
    """Let tests use made-up hostnames with respx through the SSRF guard.

    Resolves every name to a public address (no real DNS) and turns off connection
    pinning so respx routes written against the hostname still match. Pinning itself
    is covered in tests/security/package.
    """
    from synthadoc.security import ssrf

    async def resolve(host, port):
        return ["93.184.216.34"]

    def unpinned(self, target, headers, address=None):
        return target.url, {k: v for k, v in headers.items() if k.lower() != "host"}, {}

    monkeypatch.setattr(ssrf, "_system_resolver", resolve)
    monkeypatch.setattr(ssrf.GuardedClient, "_pin", unpinned)
