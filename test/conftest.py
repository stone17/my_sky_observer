"""Shared pytest setup.

Isolation rules (enforced for EVERY test, before the backend is imported):
  * All user data (settings_user.yaml, favorites, ephemerides, user sky images) and the
    image cache are redirected to a throw-away temp directory via MSO_DATA_DIR /
    MSO_CACHE_DIR. A test run can never touch the developer's real files.
  * Outbound HTTP is blocked at the httpx transport layer. Tests must mock external
    services (SkyView, Open-Meteo, N.I.N.A., JPL Horizons, astrometry.net). Tests that
    really need the network are marked ``@pytest.mark.network`` and only run when
    MSO_RUN_NETWORK_TESTS=1.
"""
import os
import shutil
import sys
import tempfile

_TEST_ROOT = tempfile.mkdtemp(prefix="mso-pytest-")
os.environ["MSO_DATA_DIR"] = os.path.join(_TEST_ROOT, "data")
os.environ["MSO_CACHE_DIR"] = os.path.join(_TEST_ROOT, "image_cache")
os.makedirs(os.environ["MSO_DATA_DIR"], exist_ok=True)
os.makedirs(os.environ["MSO_CACHE_DIR"], exist_ok=True)

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import httpx  # noqa: E402
import pytest  # noqa: E402

RUN_NETWORK_TESTS = os.environ.get("MSO_RUN_NETWORK_TESTS") == "1"


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "network: test talks to real external services (opt-in via MSO_RUN_NETWORK_TESTS=1)"
    )


def pytest_collection_modifyitems(config, items):
    if RUN_NETWORK_TESTS:
        return
    skip_network = pytest.mark.skip(reason="network test; set MSO_RUN_NETWORK_TESTS=1 to run")
    for item in items:
        if "network" in item.keywords:
            item.add_marker(skip_network)


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TEST_ROOT, ignore_errors=True)


class NetworkBlockedError(RuntimeError):
    pass


@pytest.fixture(autouse=True)
def _block_real_network(request, monkeypatch):
    """Fail fast on any un-mocked outbound request.

    Patched at the transport layer so tests that mock ``httpx.AsyncClient.get`` still
    work, and FastAPI's TestClient (which uses its own in-process transport) is
    unaffected.
    """
    if RUN_NETWORK_TESTS and "network" in request.keywords:
        yield
        return

    def _sync_blocked(self, req, *args, **kwargs):
        raise NetworkBlockedError(f"Real network access blocked in tests: {req.method} {req.url}")

    async def _async_blocked(self, req, *args, **kwargs):
        raise NetworkBlockedError(f"Real network access blocked in tests: {req.method} {req.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _sync_blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _async_blocked)
    yield


@pytest.fixture
def isolated_data_dir():
    """Path of the per-session temp data directory (USER_DATA_DIR)."""
    return os.environ["MSO_DATA_DIR"]
