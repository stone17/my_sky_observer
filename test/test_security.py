"""Regression tests for plate-solver SSRF / API-key handling and server-mode lockdown."""
import copy
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi.testclient import TestClient

import backend.config as cfg
import backend.main as main_mod
import backend.plate_solver as ps_mod
from backend.config import load_settings, redact_settings_secrets, save_settings
from backend.main import app
from backend.plate_solver import validate_astrometry_api_url

client = TestClient(app)


@pytest.fixture
def server_mode(monkeypatch):
    for mod in (cfg, main_mod, ps_mod):
        monkeypatch.setattr(mod, "SERVER_MODE", True)
    monkeypatch.delenv("MSO_ALLOW_PRIVATE_SOLVER_URL", raising=False)
    yield


@pytest.fixture
def stored_solver_settings():
    original = load_settings()
    settings = copy.deepcopy(original)
    settings["plate_solver"] = {
        "astap_path": "/opt/astap/astap",
        "astrometry_api_key": "SECRET-KEY-123",
        "astrometry_api_url": "https://nova.astrometry.net",
        "timeout_sec": 60,
    }
    save_settings(settings)
    yield settings
    save_settings(original)


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://nova.astrometry.net",
        "https://user:pw@nova.astrometry.net",
        "http://169.254.169.254",  # cloud metadata (link-local)
        "http://[fe80::1]",
        "http://0.0.0.0:8080",
        "http://224.0.0.1",
        "https://nova.astrometry.net/api?x=1",
    ],
)
def test_validate_astrometry_url_rejects_dangerous_targets(url):
    with pytest.raises(ValueError):
        validate_astrometry_api_url(url)


def test_validate_astrometry_url_allows_public_and_desktop_local():
    assert validate_astrometry_api_url("https://nova.astrometry.net/") == "https://nova.astrometry.net"
    # Desktop mode: a local astrometry.net server is a legitimate setup.
    assert validate_astrometry_api_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080"
    assert validate_astrometry_api_url("http://192.168.1.20") == "http://192.168.1.20"


def test_validate_astrometry_url_blocks_private_in_server_mode(server_mode, monkeypatch):
    with pytest.raises(ValueError):
        validate_astrometry_api_url("http://127.0.0.1:8080")
    with pytest.raises(ValueError):
        validate_astrometry_api_url("http://10.0.0.5")
    monkeypatch.setenv("MSO_ALLOW_PRIVATE_SOLVER_URL", "1")
    assert validate_astrometry_api_url("http://10.0.0.5") == "http://10.0.0.5"


def test_get_settings_never_returns_api_key(stored_solver_settings):
    res = client.get("/api/settings")
    assert res.status_code == 200
    ps = res.json()["plate_solver"]
    assert "astrometry_api_key" not in ps
    assert ps["has_astrometry_api_key"] is True
    assert "SECRET-KEY-123" not in res.text


def test_redact_settings_secrets_does_not_mutate_input():
    settings = {"plate_solver": {"astrometry_api_key": "k"}}
    out = redact_settings_secrets(settings)
    assert settings["plate_solver"]["astrometry_api_key"] == "k"
    assert "astrometry_api_key" not in out["plate_solver"]


def test_generic_settings_post_cannot_overwrite_or_blank_api_key(stored_solver_settings):
    # Echoing the redacted GET payload back must keep the stored key.
    payload = client.get("/api/settings").json()
    assert client.post("/api/settings", json=payload).status_code == 200
    assert load_settings()["plate_solver"]["astrometry_api_key"] == "SECRET-KEY-123"

    payload["plate_solver"]["astrometry_api_key"] = "attacker"
    assert client.post("/api/settings", json=payload).status_code == 200
    assert load_settings()["plate_solver"]["astrometry_api_key"] == "SECRET-KEY-123"


def test_generic_settings_post_validates_solver_url(stored_solver_settings):
    payload = {"plate_solver": {"astrometry_api_url": "http://169.254.169.254"}}
    res = client.post("/api/settings", json=payload)
    assert res.status_code == 400


def test_solver_settings_endpoint_still_saves_key(stored_solver_settings):
    res = client.post("/api/user-images/solver-settings", json={"astrometry_api_key": "NEW-KEY"})
    assert res.status_code == 200
    assert res.json()["config"]["has_astrometry_api_key"] is True
    assert "NEW-KEY" not in res.text
    assert load_settings()["plate_solver"]["astrometry_api_key"] == "NEW-KEY"


@pytest.mark.asyncio
async def test_solve_ignores_hint_url_and_key(stored_solver_settings):
    """Hints must never redirect the stored API key to another host."""
    login_resp = Mock()
    login_resp.status_code = 401
    login_resp.json.return_value = {"status": "error"}

    with patch("httpx.AsyncClient.post", new_callable=AsyncMock, return_value=login_resp) as mock_post:
        solver = ps_mod.plate_solver_registry.astrometry
        with pytest.raises(ValueError):
            await solver._solve_prepared_jpeg(
                b"\xff\xd8\xff", 100, 100, 100, 100,
                stored_solver_settings,
                {"astrometry_api_url": "https://evil.example", "astrometry_api_key": "x"},
            )
    called_url = mock_post.await_args.args[0]
    assert called_url.startswith("https://nova.astrometry.net/")
    assert "evil.example" not in called_url


def test_server_mode_blocks_astap_path_and_folder_changes(server_mode, stored_solver_settings):
    res = client.post("/api/user-images/solver-settings", json={"astap_path": "/bin/sh"})
    assert res.status_code == 403
    assert load_settings()["plate_solver"]["astap_path"] == "/opt/astap/astap"

    res = client.post("/api/user-images/folder", json={"folder": "/etc"})
    assert res.status_code == 403

    res = client.post("/api/user-images/pick-folder", json={})
    assert res.status_code == 403

    res = client.post("/api/settings", json={"user_images_folder": "/etc"})
    assert res.status_code == 403

    # Unchanged values (the frontend echoes the whole settings object) are fine.
    res = client.post(
        "/api/settings",
        json={"plate_solver": {"astap_path": "/opt/astap/astap"}, "min_altitude": 25},
    )
    assert res.status_code == 200


@pytest.mark.parametrize("key", ["skyshot_path", "skyshot_index_path"])
def test_server_mode_blocks_skyshot_path_changes(server_mode, stored_solver_settings, key):
    res = client.post("/api/user-images/solver-settings", json={key: "/bin/sh"})
    assert res.status_code == 403
    assert not load_settings()["plate_solver"].get(key)

    res = client.post("/api/settings", json={"plate_solver": {key: "/bin/sh"}})
    assert res.status_code == 403


def test_atomic_write_falls_back_when_dir_not_writable(tmp_path, monkeypatch):
    """A root-owned data dir with a writable file must not make saves fail."""
    import builtins
    from backend.config import atomic_write_text

    target = tmp_path / "settings_user.yaml"
    target.write_text("old", encoding="utf-8")
    real_open = builtins.open

    def fake_open(file, mode="r", *args, **kwargs):
        if ".tmp." in str(file) and "w" in mode:
            raise PermissionError(13, "Permission denied", str(file))
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)
    atomic_write_text(str(target), "new")
    assert target.read_text(encoding="utf-8") == "new"

    missing = tmp_path / "missing.yaml"
    with pytest.raises(PermissionError):
        atomic_write_text(str(missing), "x")
