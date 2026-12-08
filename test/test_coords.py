import pytest
from fastapi.testclient import TestClient

from backend.coords import CoordinateParseError, parse_dec_deg, parse_ra_deg, wrap_ra_deg
from backend.main import app

client = TestClient(app)


@pytest.mark.parametrize(
    "value,expected",
    [
        (10.68, 10.68),
        ("10.68", 10.68),  # numeric string = degrees, NOT hours (was 160.2°)
        ("00h42m44.3s", 10.6846),
        ("0 42 44.3", 10.6846),
        ("0:42:44.3", 10.6846),
        (-10.0, 350.0),
        (370.0, 10.0),
        ("10d41m", 10.6833),
    ],
)
def test_parse_ra_deg(value, expected):
    assert parse_ra_deg(value) == pytest.approx(expected, abs=1e-3)


@pytest.mark.parametrize(
    "value,expected",
    [
        (41.27, 41.27),
        ("41.27", 41.27),
        ("+41d16m09s", 41.2692),
        ("+43° 08' 11\"", 43.1364),
        ("-05:23:28", -5.3911),
    ],
)
def test_parse_dec_deg(value, expected):
    assert parse_dec_deg(value) == pytest.approx(expected, abs=1e-3)


@pytest.mark.parametrize("bad", ["", "abc", "95", 91.0, -90.5, float("nan")])
def test_parse_dec_rejects_invalid(bad):
    with pytest.raises(CoordinateParseError):
        parse_dec_deg(bad)


def test_wrap_ra_deg_edges():
    assert wrap_ra_deg(360.0) == 0.0
    assert wrap_ra_deg(-0.0) == 0.0
    assert wrap_ra_deg(-1e-12) < 360.0


def test_fetch_custom_image_bad_coords_is_400():
    res = client.post("/api/fetch-custom-image", json={"ra": "garbage", "dec": "+10", "fov": 1.0})
    assert res.status_code == 400
    res = client.post("/api/fetch-custom-image", json={"ra": 10.0, "dec": "not-a-dec", "fov": 1.0})
    assert res.status_code == 400


def test_nina_out_of_range_dec_is_400_not_502():
    res = client.post("/api/nina/framing", json={"ra": 10.0, "dec": 95.0, "rotation": 0})
    assert res.status_code == 400


def test_wrap_delta_ra_across_zero():
    import numpy as np
    from backend.data_manager import wrap_delta_ra_deg, wrap_delta_ra_rad

    assert wrap_delta_ra_deg(359.9 - 0.1) == pytest.approx(-0.2)
    assert wrap_delta_ra_deg(0.1 - 359.9) == pytest.approx(0.2)
    assert float(wrap_delta_ra_rad(np.radians(359.95) - np.radians(0.05))) == pytest.approx(np.radians(-0.1))
