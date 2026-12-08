import sys
import os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import copy
import httpx
import json
import asyncio
import shutil
import subprocess
import time
import pytest
from fastapi.testclient import TestClient
from unittest.mock import patch, AsyncMock, Mock

# It's better to test the app directly using the TestClient
from backend.main import (
    app,
    load_settings,
    save_settings,
    load_favorites,
    save_favorites,
    invalidate_settings_cache,
    FAVORITES_USER_FILE,
    CACHE_DIR,
    SETTINGS_USER_FILE,
    SETTINGS_JSON_LEGACY,
    USER_DATA_DIR,
)

# A single TestClient whose lifespan/portal is entered once for the whole session (see
# setup_and_teardown), instead of spinning up a fresh event loop per request.
client = TestClient(app)


def cache_path_from_url(url: str) -> str:
    """Map a /cache/... URL returned by the API to its file inside CACHE_DIR."""
    return os.path.join(CACHE_DIR, url.split("/cache/", 1)[1])

# --- Test Data ---
TEST_SETTINGS = {
    "telescope": {"focal_length": 800},
    "camera": {"sensor_width": 17.5, "sensor_height": 13},
    "location": {"latitude": 40.7128, "longitude": -74.0060}, # New York
    "catalogs": ["messier"],
    "min_altitude": 20.0,
    "sort_key": "size"
}

@pytest.fixture(scope="session", autouse=True)
def setup_and_teardown():
    # conftest.py points USER_DATA_DIR / CACHE_DIR at a temp folder, so these writes
    # never reach the developer's real settings, favorites or image cache.
    assert "mso-pytest-" in USER_DATA_DIR, "tests must run with an isolated data dir"
    assert "mso-pytest-" in CACHE_DIR, "tests must run with an isolated image cache"
    client.__enter__()
    save_settings(copy.deepcopy(TEST_SETTINGS))
    try:
        yield
    finally:
        client.__exit__(None, None, None)

def test_get_presets():
    """Tests the /api/presets endpoint."""
    response = client.get("/api/presets")
    assert response.status_code == 200
    data = response.json()
    assert "cameras" in data
    assert "ASI1600MM Pro" in data["cameras"]

def test_get_settings():
    """Tests reading settings via /api/settings."""
    response = client.get("/api/settings")
    assert response.status_code == 200
    retrieved_settings = response.json()
    # Compare focal length as a key indicator
    assert retrieved_settings["telescope"]["focal_length"] == TEST_SETTINGS["telescope"]["focal_length"]

def test_set_settings():
    """Tests writing settings via /api/settings."""
    new_settings = copy.deepcopy(TEST_SETTINGS)
    new_settings["telescope"]["focal_length"] = 1200
    
    response = client.post("/api/settings", json=new_settings)
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    
    # Verify the settings were actually saved
    loaded_settings = load_settings()
    assert loaded_settings["telescope"]["focal_length"] == 1200
    
    # Restore original test settings
    save_favorites([], filter_favorites_only=False)
    save_settings(copy.deepcopy(TEST_SETTINGS))


def test_favorites_user_folder_file_persistence():
    """Verify that favorites are stored in the user folder file and survive restarts."""
    assert os.path.abspath(FAVORITES_USER_FILE).startswith(os.path.abspath(USER_DATA_DIR))

    # 1. Save via /api/favorites endpoint
    post_res = client.post(
        "/api/favorites",
        json={"favorites": ["NGC 7000", "M 31", "NGC 7000"], "filter_favorites_only": True},
    )
    assert post_res.status_code == 200
    post_data = post_res.json()
    assert post_data["favorites"] == ["NGC 7000", "M 31"]
    assert post_data["filter_favorites_only"] is True
    assert os.path.exists(FAVORITES_USER_FILE)

    # 2. Simulate app restart by invalidating in-memory settings cache and removing local settings_user.yaml
    invalidate_settings_cache()
    if os.path.exists(SETTINGS_USER_FILE):
        os.remove(SETTINGS_USER_FILE)

    # 3. Verify /api/favorites and /api/settings both reload favorites from the user folder file
    fav_res = client.get("/api/favorites")
    assert fav_res.status_code == 200
    assert fav_res.json()["favorites"] == ["NGC 7000", "M 31"]
    assert fav_res.json()["filter_favorites_only"] is True

    settings_res = client.get("/api/settings")
    assert settings_res.status_code == 200
    cs = settings_res.json()["client_settings"]
    assert cs["favorites"] == ["NGC 7000", "M 31"]
    assert cs["filter_favorites_only"] is True

    # Clean up back to test state
    save_favorites([], filter_favorites_only=False)
    save_settings(copy.deepcopy(TEST_SETTINGS))

def _json_response(payload, status_code=200):
    resp = Mock()
    resp.status_code = status_code
    resp.json.return_value = payload
    resp.raise_for_status = Mock()
    return resp


def test_geocode_city():
    """Tests the /api/geocode endpoint with a valid city (Open-Meteo mocked)."""
    payload = {
        "results": [
            {"name": "London", "country": "United Kingdom", "admin1": "England",
             "latitude": 51.50853, "longitude": -0.12574},
        ]
    }
    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = _json_response(payload)
        response = client.get("/api/geocode?city=London")
        assert mock_get.await_args.kwargs["params"]["name"] == "London"
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) > 0
    # Check for expected keys in the first result
    assert "name" in data[0]
    assert "country" in data[0]
    assert "latitude" in data[0]
    assert "longitude" in data[0]
    assert data[0]['name'] == 'London'
    assert data[0]["latitude"] == 51.5085

def test_geocode_city_invalid():
    """Tests the /api/geocode endpoint with a short/invalid query."""
    response = client.get("/api/geocode?city=X")
    assert response.status_code == 400
    assert "error" in response.json()

def test_nina_framing_endpoint():
    """Tests the /api/nina/framing endpoint validation."""
    # Test invalid request (missing fields)
    response = client.post("/api/nina/framing", json={})
    assert response.status_code == 422

    # Test valid request structure but likely fails connection (since NINA isn't running)
    # We expect a 502 Bad Gateway or similar if it tries to connect and fails
    payload = {
        "ra": "05h 34m 31.9s",
        "dec": "+22d 00m 52.2s",
        "rotation": 45.0
    }
    
    # Simulate N.I.N.A. not running (never touch a real localhost:1888 instance).
    with patch(
        "httpx.AsyncClient.get",
        new_callable=AsyncMock,
        side_effect=httpx.ConnectError("connection refused"),
    ):
        response = client.post("/api/nina/framing", json=payload)
    assert response.status_code == 502
    assert "Could not connect to N.I.N.A" in response.json()['detail']

# This is the most complex test. We need to run the server in a separate process
# because the streaming endpoint uses asyncio.to_thread which can cause issues
# with the TestClient's event loop management in some complex async scenarios.

@pytest.mark.network
@pytest.mark.asyncio
async def test_stream_and_download():
    """
    Live integration test for /api/stream-objects (real SkyView downloads).
    Opt-in only: MSO_RUN_NETWORK_TESTS=1. Uses the isolated temp CACHE_DIR.
    """
    TEST_PORT = 8001
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    server_process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(TEST_PORT)],
        cwd=repo_root,
        env=dict(os.environ),
        stdout=subprocess.DEVNULL, # Suppress server noise in test output
        stderr=subprocess.DEVNULL
    )

    try:
        # Wait for the server to start
        is_server_ready = False
        for _ in range(20):
            try:
                async with httpx.AsyncClient() as async_client:
                    response = await async_client.get(f"http://127.0.0.1:{TEST_PORT}/api/catalogs")
                    if response.status_code == 200:
                        is_server_ready = True
                        break
            except Exception:
                await asyncio.sleep(0.5)

        if not is_server_ready:
            pytest.fail("Server failed to start.")

        # Test Logic
        download_verified = False
        params = {
            "focal_length": 1200, "sensor_width": 17.5, "sensor_height": 13,
            "latitude": 40.7, "longitude": -74.0, "catalogs": "messier",
            "sort_key": "size",
        }

        async with httpx.AsyncClient(timeout=30) as http_client:
            # Downloads are started explicitly; the SSE stream only reports progress.
            start = await http_client.post(
                f"http://127.0.0.1:{TEST_PORT}/api/downloads/start",
                params=params,
                json={"download_mode": "filtered", "target_names": ["M 45", "M 31"]},
            )
            assert start.status_code == 200
            async with http_client.stream("GET", f"http://127.0.0.1:{TEST_PORT}/api/stream-objects", params=params) as response:
                assert response.status_code == 200
                
                async for line in response.aiter_lines():
                    if not line.strip(): continue
                    
                    if line.startswith("event: image_status"):
                        # We found the event type, now get the data
                        continue 
                        
                    if line.startswith("data:"):
                        data_str = line.split(":", 1)[1].strip()
                        if not data_str: continue
                        
                        try:
                            data = json.loads(data_str)
                            # Check if this is the success event we want
                            if data.get("status") == "cached" and "url" in data:
                                print(f"Verified download for: {data['name']}")
                                download_verified = True
                                break
                        except:
                            pass

    finally:
        server_process.terminate()
        server_process.wait()

    assert download_verified, "Did not receive 'cached' status event for any image."

def test_fetch_custom_image_failure_html():
    """
    Tests that a 200 OK response containing HTML (SkyView error) raises a proper error.
    FIX: Mocks httpx instead of requests.
    """
    
    # We mock the return value of the async get call
    mock_resp = Mock()
    mock_resp.status_code = 200
    mock_resp.headers = {"Content-Type": "text/html"}
    mock_resp.text = "<html>Error: No data found</html>"
    mock_resp.raise_for_status = Mock()

    # Patch httpx.AsyncClient.get
    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = mock_resp
        
        req = {"ra": "00h 00m 00s", "dec": "+00d 00m 00s", "fov": 1.0}
        resp = client.post("/api/fetch-custom-image", json=req)

        # Should be 500 because we raise ValueError -> HTTPException(500)
        assert resp.status_code == 500
        assert "SkyView returned text/html" in resp.json()["detail"]

def test_nina_framing_endpoint_mock():
    """Tests the NINA endpoint with mocked httpx for success."""
    from unittest.mock import patch, AsyncMock, Mock

    payload = {
        "ra": "05h 34m 31.9s",
        "dec": "+22d 00m 52.2s",
        "rotation": 45.0
    }

    mock_resp = Mock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"Success": True}
    mock_resp.raise_for_status = Mock()

    # The backend code does: async with httpx.AsyncClient() as client: await client.get(...)
    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = mock_resp

        # Use the global client defined at the top level
        response = client.post("/api/nina/framing", json=payload)
        assert response.status_code == 200
        assert response.json() == {"status": "success", "message": "Sent to N.I.N.A"}

def test_fetch_custom_image_fov():
    """
    Tests that downloading images with different FOVs results in different images.
    Mocks the network call to avoid SkyView rate limits.
    """
    from unittest.mock import patch, Mock
    from PIL import Image
    import io

    # Generate valid JPEG bytes
    def create_dummy_jpeg(color, size=(10, 10)):
        img = Image.new('L', size, color=color)
        buf = io.BytesIO()
        img.save(buf, format='JPEG')
        return buf.getvalue()

    dummy_img_1 = create_dummy_jpeg(0)   # Black
    dummy_img_2 = create_dummy_jpeg(255) # White

    mock_resp = Mock()
    mock_resp.status_code = 200
    mock_resp.headers = {"Content-Type": "image/jpeg"}
    mock_resp.raise_for_status = Mock()

    async def side_effect(url, params=None, **kwargs):
        # Return different content based on the requested FOV
        size = float((params or {}).get("Size", 0))
        mock_resp.content = dummy_img_2 if abs(size - 5.0) < 1e-6 else dummy_img_1
        return mock_resp

    # The backend downloads through httpx.AsyncClient (never requests).
    with patch("httpx.AsyncClient.get", new_callable=AsyncMock, side_effect=side_effect):
        # M45 coordinates
        ra = "03h 47m 24s"
        dec = "+24d 07m 00s"

        # Request 1: FOV 1.0 degree
        req1 = {"ra": ra, "dec": dec, "fov": 1.0}
        resp1 = client.post("/api/fetch-custom-image", json=req1)
        assert resp1.status_code == 200
        url1 = resp1.json()["url"]

        # Request 2: FOV 5.0 degrees
        req2 = {"ra": ra, "dec": dec, "fov": 5.0}
        resp2 = client.post("/api/fetch-custom-image", json=req2)
        assert resp2.status_code == 200
        url2 = resp2.json()["url"]

        # Get the file paths from the URLs
        path1 = cache_path_from_url(url1)
        path2 = cache_path_from_url(url2)

        assert os.path.exists(path1)
        assert os.path.exists(path2)

        with open(path1, "rb") as f1: data1 = f1.read()
        with open(path2, "rb") as f2: data2 = f2.read()

        assert data1 != data2, "Images with different FOVs should differ in content"

def test_fetch_custom_image_with_special_chars():
    """
    Tests that downloading images with special characters in RA/Dec works (sanitization).
    Mocks network.
    """
    from unittest.mock import patch, Mock
    from PIL import Image
    import io

    # Generate valid JPEG bytes
    img = Image.new('L', (10, 10), color=128)
    buf = io.BytesIO()
    img.save(buf, format='JPEG')
    dummy_img = buf.getvalue()

    mock_resp = Mock()
    mock_resp.status_code = 200
    mock_resp.headers = {"Content-Type": "image/jpeg"}
    mock_resp.content = dummy_img
    mock_resp.raise_for_status = Mock()

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock, return_value=mock_resp):
        # Coordinates with special chars
        ra = "17h 17m 07.3s"
        dec = "+43° 08' 11\""

        req = {"ra": ra, "dec": dec, "fov": 1.0}
        resp = client.post("/api/fetch-custom-image", json=req)
        assert resp.status_code == 200, f"Request failed: {resp.text}"
        url = resp.json()["url"]

        path = cache_path_from_url(url)

        assert os.path.exists(path)
        assert '"' not in path
        assert '°' not in path


def test_stream_objects_preloads_altitude_graphs_even_when_saved_types_none():
    """
    Tests that passing selected_types='' ('All' types) overrides any saved ['__NONE__']
    in settings and streams preloaded altitude_graph data in object_details events.
    """
    from types import SimpleNamespace
    from backend.stream_service import apply_stream_query_overrides

    settings = {
        "selected_types": ["__NONE__"],
        "client_settings": {"selected_types": ["__NONE__"]},
    }
    dummy_req = SimpleNamespace(query_params={"selected_types": ""})
    apply_stream_query_overrides(
        settings,
        dummy_req,
        400.0,
        23.5,
        15.6,
        52.5,
        13.4,
        "messier",
        "time",
    )
    assert settings["selected_types"] == []
    assert settings["client_settings"]["selected_types"] == []

    params = (
        "focal_length=400&sensor_width=23.5&sensor_height=15.6"
        "&latitude=40.7&longitude=-74.0&catalogs=messier&sort_key=time"
        "&selected_types=&download_mode=none"
    )
    with client.stream("GET", f"/api/stream-objects?{params}") as response:
        assert response.status_code == 200
        details_events = []
        current_event = None
        for line in response.iter_lines():
            if not line:
                continue
            if line.startswith("event:"):
                current_event = line.split("event:", 1)[1].strip()
            elif line.startswith("data:") and current_event in ("object_details", "object_details_batch"):
                data_str = line.split("data:", 1)[1].strip()
                parsed = json.loads(data_str)
                if current_event == "object_details_batch":
                    shared_moon = parsed.get("moon_graph", [])
                    shared_sun = parsed.get("sun_graph", [])
                    for item in parsed.get("items", []):
                        item.setdefault("moon_graph", shared_moon)
                        item.setdefault("sun_graph", shared_sun)
                        details_events.append(item)
                else:
                    details_events.append(parsed)
                if len(details_events) >= 3:
                    break

        assert len(details_events) >= 1, "Expected object_details events to be streamed"
        first_detail = details_events[0]
        assert "altitude_graph" in first_detail and len(first_detail["altitude_graph"]) > 0
        assert "moon_graph" in first_detail and len(first_detail["moon_graph"]) > 0
        assert "sun_graph" in first_detail and len(first_detail["sun_graph"]) > 0
        assert "hours_above_min" in first_detail


def test_smart_catalog_collation_and_aliases():
    """
    Tests that cross-catalog objects at the same coordinates or inside the same nebula
    complex (e.g., M 31 / NGC 0224 / UGC 00454 and Rosette Nebula NGC 2237 / 2238 / 2239 / 2244 / Sh2-275)
    are collated into a single primary target with all same-names in `aliases` and distinct
    sub-components in `sub_objects`.
    """
    from backend.data_manager import CatalogManager

    catalogs = CatalogManager()
    df = catalogs.get_all_objects(["messier", "ngc", "ic", "sharpless", "collinder", "ugc"])
    assert not df.empty

    # M 31, M 32, and M 110 should collate their NGC synonyms while remaining distinct Messier entries
    m31_rows = df[df["id"] == "M 31"]
    assert len(m31_rows) == 1
    assert "NGC 224" in m31_rows.iloc[0]["aliases"]
    assert df[df["id"] == "NGC 0224"].empty
    assert len(df[df["id"] == "M 32"]) == 1
    assert "NGC 221" in df[df["id"] == "M 32"].iloc[0]["aliases"]
    assert len(df[df["id"] == "M 110"]) == 1
    assert "NGC 205" in df[df["id"] == "M 110"].iloc[0]["aliases"]

    # Rosette Nebula (NGC 2237) should collate NGC 2238, NGC 2239, NGC 2244, NGC 2246, LBN 948
    rosette = df[df["id"].str.contains("2237")]
    assert len(rosette) == 1
    rosette_row = rosette.iloc[0]
    for expected_alias in ("NGC 2238", "NGC 2239", "NGC 2244", "NGC 2246", "LBN 948"):
        assert expected_alias in rosette_row["aliases"]
    assert isinstance(rosette_row["sub_objects"], list)
    assert len(rosette_row["sub_objects"]) >= 2

    # Separate Messier objects M 42 and M 43 must remain distinct primary targets
    assert len(df[df["id"] == "M 42"]) == 1
    assert len(df[df["id"] == "M 43"]) == 1

    # Verify newly added catalogs (caldwell, lbn, ldn, vdb) and enriched named targets
    full_df = catalogs.get_all_objects(
        ["messier", "caldwell", "ngc", "ic", "sharpless", "barnard", "lbn", "ldn", "vdb", "others"]
    )
    cave = full_df[full_df["id"] == "C 9"]
    assert len(cave) == 1
    assert "Cave" in cave.iloc[0]["name"]
    assert "Sh2-155" in cave.iloc[0]["aliases"]

    tulip = full_df[full_df["id"] == "Sh2-101"]
    assert len(tulip) == 1
    assert "Tulip" in tulip.iloc[0]["name"]

    horsehead = full_df[full_df["id"] == "B 33"]
    assert len(horsehead) == 1
    assert "Horsehead" in horsehead.iloc[0]["name"]

    shark = full_df[full_df["id"] == "LDN 1235"]
    assert len(shark) == 1
    assert "Shark" in shark.iloc[0]["name"]


def test_time_window_hour_range_filter():
    """
    Tests the Hour Range (Time Window) filter in AstroCalculator and stream query overrides:
    - 6pm to midnight (18:00 to 00:00) window restricts visible hours
    - Fallback to astronomical night start/end when window strings are empty
    - Query param overrides for filter_active_time_window, time_window_start, time_window_end, tz_offset
    """
    from types import SimpleNamespace
    from astropy.time import Time
    from backend.astro_utils import AstroCalculator
    from backend.models import AltitudePoint
    from backend.stream_service import apply_stream_query_overrides

    calc = AstroCalculator()
    assert calc.parse_hhmm_to_minutes("18:00") == 1080
    assert calc.parse_hhmm_to_minutes("00:00") == 0
    assert calc.parse_hhmm_to_minutes("24:00") == 0
    assert calc.parse_hhmm_to_minutes("invalid") is None

    # Create a 13-point hourly grid from 16:00 UTC to 04:00 UTC next day (tz_offset=0)
    times = Time(
        [
            "2026-11-07T16:00:00Z",
            "2026-11-07T17:00:00Z",
            "2026-11-07T18:00:00Z",
            "2026-11-07T19:00:00Z",
            "2026-11-07T20:00:00Z",
            "2026-11-07T21:00:00Z",
            "2026-11-07T22:00:00Z",
            "2026-11-07T23:00:00Z",
            "2026-11-08T00:00:00Z",
            "2026-11-08T01:00:00Z",
            "2026-11-08T02:00:00Z",
            "2026-11-08T03:00:00Z",
            "2026-11-08T04:00:00Z",
        ]
    )

    # 18:00 to 00:00 (6pm till midnight) -> indices 2..8 (7 points: 18, 19, 20, 21, 22, 23, 00)
    mask_6pm_midnight = calc.build_time_window_mask(
        times=times,
        start_str="18:00",
        end_str="00:00",
        tz_offset_minutes=0,
    )
    assert list(mask_6pm_midnight) == [
        False,
        False,
        True,
        True,
        True,
        True,
        True,
        True,
        True,
        False,
        False,
        False,
        False,
    ]

    # Fallback to astronomical night when start_str and end_str are empty
    twilight = {"night": ["2026-11-07T19:00:00Z", "2026-11-08T02:00:00Z"]}
    mask_astro_default = calc.build_time_window_mask(
        times=times,
        start_str="",
        end_str="",
        tz_offset_minutes=0,
        twilight_periods=twilight,
    )
    assert list(mask_astro_default) == [
        False,
        False,
        False,
        True,
        True,
        True,
        True,
        True,
        True,
        True,
        True,
        False,
        False,
    ]

    # Check calculate_time_above_altitude with and without time window
    points = [AltitudePoint(time=t.isot + "Z", altitude=45.0) for t in times]
    full_hours = calc.calculate_time_above_altitude(points, min_altitude=30.0)
    window_hours = calc.calculate_time_above_altitude(
        points,
        min_altitude=30.0,
        time_window_active=True,
        time_window_start="18:00",
        time_window_end="00:00",
        tz_offset_minutes=0,
    )
    assert full_hours == 13.0
    assert window_hours == 7.0

    # Check query param overrides
    settings = {"client_settings": {}}
    dummy_req = SimpleNamespace(
        query_params={
            "filter_active_time_window": "true",
            "time_window_start": "18:00",
            "time_window_end": "00:00",
            "tz_offset": "-60",
        }
    )
    apply_stream_query_overrides(
        settings,
        dummy_req,
        400.0,
        23.5,
        15.6,
        52.5,
        13.4,
        "messier",
        "time",
    )
    assert settings["filter_active_time_window"] is True
    assert settings["client_settings"]["filter_active_time_window"] is True
    assert settings["time_window_start"] == "18:00"
    assert settings["time_window_end"] == "00:00"
    assert settings["tz_offset"] == -60.0


def test_cache_status_setup_hash_and_download_progress(tmp_path):
    """Tests setup-specific cache status counting and download_progress already_cached reporting."""
    from backend.image_service import get_cache_status_info

    setup_a = tmp_path / "fl400_sw23.5_sh15.6_px1024_DSS2Red"
    setup_b = tmp_path / "fov_custom_1.500_px1024_DSS2Red"
    setup_a.mkdir()
    setup_b.mkdir()

    (setup_a / "M31.jpg").write_bytes(b"a" * 1024)
    (setup_a / "M42.jpg").write_bytes(b"b" * 1024)
    (setup_b / "M45.jpg").write_bytes(b"c" * 1024)

    info_a = get_cache_status_info(str(tmp_path), setup_hash="fl400_sw23.5_sh15.6_px1024_DSS2Red")
    assert info_a["count"] == 3
    assert info_a["setup_count"] == 2
    assert info_a["setup_hash"] == "fl400_sw23.5_sh15.6_px1024_DSS2Red"

    info_b = get_cache_status_info(str(tmp_path), setup_hash="fov_custom_1.500_px1024_DSS2Red")
    assert info_b["count"] == 3
    assert info_b["setup_count"] == 1


def test_min_hours_altitude_limit():
    """
    Tests that min_hours_altitude controls the lower altitude limit for visible hours
    independently of min_altitude (peak altitude threshold).
    """
    from types import SimpleNamespace
    from backend.models import Camera, Location, Telescope
    from backend.stream_service import (
        _extract_min_hours_altitude,
        apply_stream_query_overrides,
        get_sorted_objects,
    )

    # 1. Query override parsing
    settings = {"min_altitude": 45.0, "client_settings": {}}
    dummy_req = SimpleNamespace(
        query_params={
            "min_altitude": "45.0",
            "min_hours": "2.0",
            "min_hours_altitude": "20.0",
        }
    )
    apply_stream_query_overrides(
        settings,
        dummy_req,
        400.0,
        23.5,
        15.6,
        40.7,
        -74.0,
        "messier",
        "hours_above",
    )
    assert settings["min_altitude"] == 45.0
    assert settings["min_hours"] == 2.0
    assert settings["min_hours_altitude"] == 20.0
    assert settings["client_settings"]["min_hours_altitude"] == 20.0
    assert _extract_min_hours_altitude(settings) == 20.0

    # 2. Fallback to min_altitude when min_hours_altitude is absent
    assert _extract_min_hours_altitude({"min_altitude": 35.0, "client_settings": {}}) == 35.0

    # 3. Verify get_sorted_objects computes more (or equal) visible hours at 15° than at 65°
    loc = Location(latitude=40.7128, longitude=-74.0060)
    tel = Telescope(focal_length=400.0)
    cam = Camera(sensor_width=23.5, sensor_height=15.6)

    low_limit_objs = get_sorted_objects(
        {
            "catalogs": ["messier"],
            "min_altitude": 40.0,
            "min_hours_altitude": 15.0,
            "client_settings": {"min_hours_altitude": 15.0},
        },
        loc,
        tel,
        cam,
    )
    high_limit_objs = get_sorted_objects(
        {
            "catalogs": ["messier"],
            "min_altitude": 40.0,
            "min_hours_altitude": 65.0,
            "client_settings": {"min_hours_altitude": 65.0},
        },
        loc,
        tel,
        cam,
    )

    low_map = {o["id"]: o["hours_visible"] for o in low_limit_objs}
    high_map = {o["id"]: o["hours_visible"] for o in high_limit_objs}
    assert any(low_map[k] > high_map[k] for k in low_map)


def test_filter_and_object_settings_persistence():
    """
    Tests that filter settings, selected object, search query, and per-object framing
    settings persist across /api/settings saves and reloads, and that active equipment
    profiles do not clobber filter or object settings.
    """
    payload = {
        "min_altitude": 42.0,
        "sort_key": "mag",
        "active_profile": "TestRig",
        "profiles": {
            "TestRig": {
                "telescope": {"focal_length": 600},
                "camera": {"sensor_width": 23.5, "sensor_height": 15.6},
                # Simulate legacy polluted profile containing stale filter/client_settings
                "min_altitude": 10.0,
                "sort_key": "size",
                "client_settings": {"max_magnitude": 5.0, "selected_object": "M1"},
            }
        },
        "client_settings": {
            "max_magnitude": 10.5,
            "min_size": 12.0,
            "min_hours": 3.5,
            "min_hours_altitude": 25.0,
            "selected_types": ["Gal", "Neb"],
            "filter_active_alt": True,
            "filter_na_alt": False,
            "filter_active_hours": True,
            "filter_na_hours": False,
            "filter_active_mag": True,
            "filter_na_mag": False,
            "filter_active_size": True,
            "filter_na_size": False,
            "filter_active_time_window": True,
            "time_window_start": "22:30",
            "time_window_end": "03:15",
            "favorites": ["M31", "M42"],
            "filter_favorites_only": True,
            "selected_object": "M42",
            "search_query": "Orion",
            "object_settings": {
                "M42": {
                    "rotation": 135,
                    "fov": 2.75,
                    "is_manual_fov": True,
                    "custom_framed": True,
                    "center_ra": "05h35m17.3s",
                    "center_dec": "-05d23m28.0s",
                    "offset_x_pct": 12.5,
                    "offset_y_pct": -8.0,
                    "equipment_sig": "600_23.5_15.6_1.15",
                }
            },
        },
    }

    res = client.post("/api/settings", json=payload)
    assert res.status_code == 200

    get_res = client.get("/api/settings")
    assert get_res.status_code == 200
    saved = get_res.json()

    assert saved["min_altitude"] == 42.0
    assert saved["sort_key"] == "mag"

    # Profile should only retain equipment keys, not stale filter/client_settings keys
    prof = saved["profiles"]["TestRig"]
    assert "client_settings" not in prof
    assert "min_altitude" not in prof
    assert "sort_key" not in prof
    assert prof["telescope"]["focal_length"] == 600

    cs = saved["client_settings"]
    assert cs["max_magnitude"] == 10.5
    assert cs["min_size"] == 12.0
    assert cs["min_hours"] == 3.5
    assert cs["min_hours_altitude"] == 25.0
    assert cs["selected_types"] == ["Gal", "Neb"]
    assert cs["filter_na_alt"] is False
    assert cs["filter_active_time_window"] is True
    assert cs["time_window_start"] == "22:30"
    assert cs["time_window_end"] == "03:15"
    assert cs["favorites"] == ["M31", "M42"]
    assert cs["filter_favorites_only"] is True
    assert cs["selected_object"] == "M42"
    assert cs["search_query"] == "Orion"
    assert cs["object_settings"]["M42"]["rotation"] == 135
    assert cs["object_settings"]["M42"]["fov"] == 2.75
    assert cs["object_settings"]["M42"]["is_manual_fov"] is True
    assert cs["object_settings"]["M42"]["custom_framed"] is True
    assert cs["object_settings"]["M42"]["center_ra"] == "05h35m17.3s"
    assert cs["object_settings"]["M42"]["center_dec"] == "-05d23m28.0s"
    assert cs["object_settings"]["M42"]["offset_x_pct"] == 12.5
    assert cs["object_settings"]["M42"]["offset_y_pct"] == -8.0

    # Restore original test settings
    save_settings(copy.deepcopy(TEST_SETTINGS))


def test_favorites_only_batch_download_matches_catalog_ids():
    """Regression test: filter_favorites_only must match obj['id'] catalog designations (e.g. NGC 7023, M 45)."""
    from backend.stream_service import (
        _filter_objects_by_settings,
        _select_download_list,
    )

    catalog_objects = [
        {"id": "NGC 7023", "name": "Iris Nebula", "ra": 315.4, "dec": 68.16, "type": "RfN", "magnitude": 6.8, "maj_ax": 18.0},
        {"id": "IC 1985", "name": "N/A", "ra": 56.1, "dec": 31.9, "type": "HII", "magnitude": 99, "maj_ax": 5.0},
        {"id": "Sh2-170", "name": "Little Rosette", "ra": 0.4, "dec": 64.6, "type": "HII", "magnitude": 99, "maj_ax": 20.0},
        {"id": "M 45", "name": "Pleiades", "ra": 56.75, "dec": 24.11, "type": "OCl", "magnitude": 1.6, "maj_ax": 110.0},
        {"id": "NGC 9999", "name": "Unbookmarked", "ra": 120.0, "dec": 40.0, "type": "G", "magnitude": 10.0, "maj_ax": 12.0},
    ]

    settings_dict = {
        "filter_favorites_only": True,
        "favorites": ["NGC 7023", "IC 1985", "Sh2-170", "M45"],
        "filter_active_alt": False,
        "filter_na_alt": True,
        "filter_active_hours": False,
        "filter_na_hours": True,
        "filter_active_mag": False,
        "filter_na_mag": True,
        "filter_active_size": True,
        "filter_na_size": True,
        "min_size": 4.0,
    }
    filtered_candidates, fav_names, filter_favs_only = _filter_objects_by_settings(
        catalog_objects, settings_dict
    )
    selected = _select_download_list(
        mode="filtered",
        all_objects=catalog_objects,
        filtered_candidates=filtered_candidates,
        fav_names=fav_names,
        filter_favs_only=filter_favs_only,
    )

    selected_ids = [o["id"] for o in selected]
    assert selected_ids == ["NGC 7023", "IC 1985", "Sh2-170", "M 45"]


def test_wide_field_surveys_and_setup_hash_parsing():
    """Verify 'dss' and 'mellinger-r' survey sources generate valid hashes and parse back cleanly."""
    from backend.image_service import get_setup_hash, parse_setup_hash_details
    from backend.models import FetchImageRequest

    dss_hash = get_setup_hash(4.79, 4.79, 1.5, 1024, "dss")
    assert dss_hash.endswith("_r1024_dss")
    fov_dss, res_dss, src_dss = parse_setup_hash_details(dss_hash)
    assert src_dss == "dss"
    assert res_dss == 1024
    assert fov_dss is not None and abs(fov_dss - 7.19) < 0.05

    mel_hash = get_setup_hash(4.79, 4.79, 1.5, 1024, "mellinger-r")
    assert mel_hash.endswith("_r1024_mellinger-r")
    fov_mel, res_mel, src_mel = parse_setup_hash_details(mel_hash)
    assert src_mel == "mellinger-r"
    assert res_mel == 1024

    fov_custom, res_custom, src_custom = parse_setup_hash_details(
        "fov_custom_12.50_r1024_mellinger-r"
    )
    assert src_custom == "mellinger-r"
    assert res_custom == 1024
    assert fov_custom == 12.5

    req = FetchImageRequest(
        ra="05h 35m 17s", dec="-05d 23m 28s", fov=12.5, resolution=1024, source="mellinger-r"
    )
    assert req.source == "mellinger-r"


def test_skyview_read_timeout_fast_fail_and_wide_fov_fallback(tmp_path):
    """Verify ReadTimeout fails fast at moderate FOV and automatically falls back at wide FOV (>=10 deg)."""
    import asyncio
    from io import BytesIO
    from unittest.mock import AsyncMock, Mock, patch

    import httpx
    import pytest
    from PIL import Image

    from backend import image_service

    buf = BytesIO()
    Image.new("RGB", (64, 64), color=(20, 30, 50)).save(buf, format="JPEG")
    valid_jpeg_bytes = buf.getvalue()

    async def run_moderate_fov_timeout():
        calls = []

        async def fake_get(url, params=None, **kwargs):
            calls.append(params["Survey"])
            raise httpx.ReadTimeout("SkyView timed out")

        with patch("httpx.AsyncClient.get", new_callable=AsyncMock, side_effect=fake_get):
            setup_dir = str(tmp_path / "setup_mod")
            out = str(tmp_path / "setup_mod" / "mod_timeout.jpg")
            with pytest.raises(RuntimeError) as exc_info:
                await image_service._perform_skyview_download(
                    ra=10.0,
                    dec=20.0,
                    fov=7.19,
                    object_id="NGC 7023",
                    url="/cache/setup_mod/mod_timeout.jpg",
                    filepath=out,
                    setup_dir=setup_dir,
                    resolution=1024,
                    source="dss2r",
                    timeout=30,
                )
            # Must NOT retry 4 times on ReadTimeout at 7.19 deg
            assert calls == ["dss2r"]
            assert "timed out" in str(exc_info.value).lower()

    async def run_wide_fov_fallback():
        calls = []

        async def fake_get(url, params=None, **kwargs):
            survey = params["Survey"]
            calls.append(survey)
            if survey == "dss2r":
                raise httpx.ReadTimeout("DSS2 mosaic timed out")
            resp = Mock()
            resp.status_code = 200
            resp.headers = {"Content-Type": "image/jpeg"}
            resp.content = valid_jpeg_bytes
            resp.raise_for_status = Mock()
            return resp

        with patch("httpx.AsyncClient.get", new_callable=AsyncMock, side_effect=fake_get):
            setup_dir = str(tmp_path / "setup_wide")
            out = str(tmp_path / "setup_wide" / "wide_fallback.jpg")
            url = await image_service._perform_skyview_download(
                ra=56.75,
                dec=24.11,
                fov=14.0,
                object_id="M 45",
                url="/cache/setup_wide/wide_fallback.jpg",
                filepath=out,
                setup_dir=setup_dir,
                resolution=1024,
                source="dss2r",
                timeout=30,
            )
            assert calls == ["dss2r", "dss"]
            assert url == "/cache/setup_wide/wide_fallback.jpg"

    asyncio.run(run_moderate_fov_timeout())
    asyncio.run(run_wide_fov_fallback())


def test_background_download_manager_failure_telemetry():
    """Verify BackgroundDownloadManager tracks succeeded/failed counts, last_error, and per-object error updates."""
    import asyncio
    from unittest.mock import patch

    from backend.stream_service import background_download_manager

    async def fake_download_mixed(
        ra, dec, fov, name, setup_hash, resolution=1024, source="dss2r", timeout=120
    ):
        await asyncio.sleep(0.01)
        if name == "IC 1985":
            raise RuntimeError("SkyView timed out after 120s stitching dss2r mosaic")
        return f"/api/cache/{setup_hash}/{name}.jpg"

    async def run_scenario():
        with patch(
            "backend.stream_service.download_image", side_effect=fake_download_mixed
        ), patch("backend.stream_service.os.path.exists", return_value=False):
            fov_info = {
                "setup_hash": "test_telemetry_hash",
                "download_fov": 7.19,
                "img_res": 1024,
                "img_source": "dss2r",
                "img_timeout": 120,
            }
            items = [
                {"id": "NGC 7023", "ra": 315.4, "dec": 68.16},
                {"id": "IC 1985", "ra": 56.1, "dec": 31.9},
            ]
            await background_download_manager.start_job(
                download_list=items, fov_info=fov_info, mode="filtered"
            )
            for _ in range(50):
                if not background_download_manager.active:
                    break
                await asyncio.sleep(0.02)

            st = background_download_manager.get_status()
            assert st["active"] is False
            assert st["succeeded"] == 1
            assert st["failed"] == 1
            assert st["last_error_target"] == "IC 1985"
            assert "timed out" in st["last_error"].lower()
            assert "1 saved" in st["last_summary"]
            assert "1 failed" in st["last_summary"]

            updates_by_id = {u["name"]: u for u in st["object_updates"]}
            assert updates_by_id["NGC 7023"]["status"] == "cached"
            assert updates_by_id["IC 1985"]["status"] == "error"
            assert "timed out" in updates_by_id["IC 1985"]["error"].lower()

    asyncio.run(run_scenario())



def test_download_object_resolution_override():
    """Verify per-request resolution override on compute_fov_and_setup and /api/download-object."""
    from backend.models import Camera, Telescope
    from backend.stream_service import compute_fov_and_setup

    base_settings = load_settings()
    fov_hi = compute_fov_and_setup(
        Telescope(focal_length=800),
        Camera(sensor_width=17.5, sensor_height=13.0),
        base_settings,
        override_fov=2.5,
        override_resolution=2048,
    )
    assert fov_hi["img_res"] == 2048
    assert "_r2048_" in fov_hi["setup_hash"]
    assert abs(fov_hi["download_fov"] - 2.5) < 1e-6

    with pytest.raises(ValueError):
        compute_fov_and_setup(
            Telescope(focal_length=800),
            Camera(sensor_width=17.5, sensor_height=13.0),
            base_settings,
            override_resolution=9999,
        )

    with patch("backend.main.download_image", new_callable=AsyncMock) as mock_dl:
        mock_dl.return_value = f"/cache/{fov_hi['setup_hash']}/M_31.jpg"
        res_ok = client.post(
            "/api/download-object",
            json={
                "object": {"name": "M 31", "ra": 10.6847, "dec": 41.269},
                "settings": base_settings,
                "fov": 2.5,
                "resolution": 2048,
            },
        )
        assert res_ok.status_code == 200
        payload = res_ok.json()
        assert payload["status"] == "cached"
        assert payload["resolution"] == 2048
        assert "_r2048_" in payload["url"]
        assert "_r2048_" in payload["setup_hash"]
        assert mock_dl.await_args.kwargs["resolution"] == 2048

    res_bad = client.post(
        "/api/download-object",
        json={
            "object": {"name": "M 31", "ra": 10.6847, "dec": 41.269},
            "settings": base_settings,
            "resolution": 8192,
        },
    )
    assert res_bad.status_code == 400



def test_list_cached_sky_images_and_endpoint(tmp_path):
    """Verify cached sky survey images across standard, custom-FOV, and custom-RA/Dec folders resolve RA/Dec/FOV accurately."""
    from backend.image_service import (
        get_cache_status_info,
        list_cached_sky_images,
        save_custom_image_meta,
    )

    std_hash = "fov_2.00_1.50_p1.15_r1024_dss2r"
    std_dir = tmp_path / std_hash
    std_dir.mkdir()
    (std_dir / f"M_42_{std_hash}.jpg").write_bytes(b"fakejpg1")

    cfov_hash = "fov_custom_4.50_r2048_dss2r"
    cfov_dir = tmp_path / cfov_hash
    cfov_dir.mkdir()
    (cfov_dir / f"M_31_{cfov_hash}.jpg").write_bytes(b"fakejpg2")

    custom_hash = "custom_abcdef123456"
    custom_dir = tmp_path / custom_hash
    custom_dir.mkdir()
    (custom_dir / f"RADEC_83.822_-5.391_{custom_hash}.jpg").write_bytes(b"fakejpg3")
    save_custom_image_meta(
        setup_hash=custom_hash,
        ra=83.822,
        dec=-5.391,
        fov=3.25,
        resolution=1024,
        source="dss2r",
        cache_dir=str(tmp_path),
    )

    # Sidecar meta.json must not inflate image cache count
    status_info = get_cache_status_info(str(tmp_path), setup_hash=custom_hash)
    assert status_info["count"] == 3
    assert status_info["setup_count"] == 1

    imgs = list_cached_sky_images(
        cache_dir=str(tmp_path), active_setup_hash=std_hash
    )
    assert len(imgs) == 3

    by_name = {i["name"]: i for i in imgs}
    assert "M 42" in by_name
    assert by_name["M 42"]["common_name"] == "Orion Nebula"
    assert abs(by_name["M 42"]["fov"] - 2.3) < 0.01
    assert by_name["M 42"]["is_active_setup"] is True

    assert "M 31" in by_name
    assert abs(by_name["M 31"]["fov"] - 4.5) < 0.01

    custom_items = [i for i in imgs if i["is_custom"]]
    assert len(custom_items) == 1
    assert abs(custom_items[0]["fov"] - 3.25) < 0.01
    assert abs(custom_items[0]["ra"] - 83.822) < 0.01

    # Also verify FastAPI endpoint returns valid payload
    res = client.get("/api/cache/sky-images")
    assert res.status_code == 200
    assert "images" in res.json()
    assert isinstance(res.json()["images"], list)



def test_background_downloads_continue_without_client_and_stop():
    """Verify background downloads run independently of HTTP/SSE connections and can be stopped."""
    import asyncio
    from unittest.mock import patch

    from backend.stream_service import background_download_manager

    downloaded_ids = []

    async def fake_download_image(
        ra, dec, fov, name, setup_hash, resolution=1024, source="dss2r", timeout=120
    ):
        await asyncio.sleep(0.02)
        downloaded_ids.append(name)
        return f"/api/cache/{setup_hash}/{name}.jpg"

    async def run_scenario():
        with patch(
            "backend.stream_service.download_image", side_effect=fake_download_image
        ), patch("backend.stream_service.os.path.exists", return_value=False):
            fov_info = {
                "setup_hash": "test_bg_hash",
                "download_fov": 2.0,
                "img_res": 1024,
                "img_source": "dss2r",
                "img_timeout": 120,
            }
            items = [
                {"id": "M31", "ra": 10.68, "dec": 41.26},
                {"id": "M42", "ra": 83.82, "dec": -5.39},
                {"id": "M45", "ra": 56.75, "dec": 24.11},
            ]
            status = await background_download_manager.start_job(
                download_list=items, fov_info=fov_info, mode="filtered"
            )
            assert status["active"] is True
            assert status["total"] == 3

            # Wait for background completion with no connected SSE client
            for _ in range(50):
                if not background_download_manager.active:
                    break
                await asyncio.sleep(0.02)

            final_status = background_download_manager.get_status()
            assert final_status["active"] is False
            assert final_status["current"] == 3
            assert set(downloaded_ids) == {"M31", "M42", "M45"}

    asyncio.run(run_scenario())

    # Also test REST endpoints /api/downloads/status and /api/downloads/stop
    status_res = client.get("/api/downloads/status")
    assert status_res.status_code == 200
    assert status_res.json()["active"] is False

    stop_res = client.post("/api/downloads/stop")
    assert stop_res.status_code == 200
    assert stop_res.json()["status"] == "stopped"
    assert stop_res.json()["active"] is False


def test_image_resolution_persistence_with_active_profile_and_legacy_keys():
    """Verify image_server.resolution persists across restarts and is never overwritten by profiles or legacy keys."""
    from backend.config import invalidate_settings_cache
    from backend.models import Camera, Telescope
    from backend.stream_service import compute_fov_and_setup

    # 1. Create a profile that attempts to include a stale image_server
    prof_payload = {
        "telescope": {"focal_length": 600},
        "camera": {"sensor_width": 23.5, "sensor_height": 15.6},
        "image_padding": 1.15,
        "image_server": {"resolution": 512, "source": "dss2b", "timeout": 60},
    }
    res_prof = client.post("/api/profiles/MyRig", json=prof_payload)
    assert res_prof.status_code == 200

    # 2. Update settings with active_profile="MyRig" and image_server.resolution=2048
    res_post = client.post(
        "/api/settings",
        json={
            "active_profile": "MyRig",
            "image_server": {"resolution": 2048, "source": "dss2ir", "timeout": 180},
            "image_resolution": 1024,  # Stale flat legacy key should be ignored when image_server.resolution is present
        },
    )
    assert res_post.status_code == 200

    # 3. Simulate restart by invalidating in-memory settings cache
    invalidate_settings_cache()

    res_get = client.get("/api/settings")
    assert res_get.status_code == 200
    loaded = res_get.json()
    assert loaded["image_server"]["resolution"] == 2048
    assert loaded["image_server"]["source"] == "dss2ir"
    assert loaded["image_server"]["timeout"] == 180
    assert "image_resolution" not in loaded
    assert "image_server" not in loaded["profiles"].get("MyRig", {})

    # 4. Verify compute_fov_and_setup uses image_server.resolution (2048)
    fov_info = compute_fov_and_setup(
        Telescope(focal_length=600),
        Camera(sensor_width=23.5, sensor_height=15.6),
        loaded,
    )
    assert fov_info["img_res"] == 2048
    assert "_r2048_" in fov_info["setup_hash"]

    # Restore original test settings
    save_settings(copy.deepcopy(TEST_SETTINGS))









def test_profile_names_with_special_characters_round_trip():
    """Profile names such as '8" f/4 Newton' must work through URL-encoded paths."""
    from urllib.parse import quote

    name = '8" f/4 Newton'
    path = f"/api/profiles/{quote(name, safe='')}"
    res = client.post(path, json={"telescope": {"focal_length": 800}})
    assert res.status_code == 200
    assert name in client.get("/api/profiles").json()
    assert client.delete(path).status_code == 200
    assert name not in client.get("/api/profiles").json()


def test_stream_get_never_starts_global_download_job():
    """EventSource reconnects with download_mode=all must not (re)start downloads."""
    from backend.stream_service import background_download_manager

    with patch.object(background_download_manager, "start_job", new_callable=AsyncMock) as start_job:
        params = (
            "focal_length=400&sensor_width=23.5&sensor_height=15.6"
            "&latitude=40.7&longitude=-74.0&catalogs=messier&sort_key=time"
            "&download_mode=all"
        )
        with client.stream("GET", f"/api/stream-objects?{params}") as response:
            assert response.status_code == 200
            for _ in response.iter_lines():
                pass
        start_job.assert_not_called()


def test_select_named_objects_preserves_order_and_ignores_unknown():
    from backend.stream_service import _select_named_objects

    objs = [{"id": "M 1", "name": "Crab"}, {"id": "M 31", "name": "Andromeda"}, {"id": "NGC 7000", "name": "N/A"}]
    picked = _select_named_objects(objs, ["NGC 7000", "nope", "M 1", "M 1"])
    assert [o["id"] for o in picked] == ["NGC 7000", "M 1"]
