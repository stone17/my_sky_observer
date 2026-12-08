import locale
from datetime import datetime, timezone

import pytest

from backend.astro_utils import format_horizons_time, parse_horizons_time, parse_user_time_to_utc


def test_format_uses_english_months_regardless_of_locale():
    dt = datetime(2026, 12, 8, 21, 5)
    old = locale.setlocale(locale.LC_TIME)
    try:
        for candidate in ("de_DE.UTF-8", "fr_FR.UTF-8", "German_Germany.1252"):
            try:
                locale.setlocale(locale.LC_TIME, candidate)
                break
            except locale.Error:
                continue
        assert format_horizons_time(dt) == "2026-Dec-08 21:05"
        assert parse_horizons_time("2026-May-01 00:30") == datetime(2026, 5, 1, 0, 30, tzinfo=timezone.utc)
    finally:
        locale.setlocale(locale.LC_TIME, old)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("2026-Dec-08 21:05", datetime(2026, 12, 8, 21, 5, tzinfo=timezone.utc)),
        (" 2026-dec-08 21:05:30.123", datetime(2026, 12, 8, 21, 5, 30, tzinfo=timezone.utc)),
        ("2026-Feb-03", datetime(2026, 2, 3, tzinfo=timezone.utc)),
    ],
)
def test_parse_horizons_time(text, expected):
    assert parse_horizons_time(text) == expected


def test_parse_horizons_time_rejects_unknown_month():
    with pytest.raises(ValueError):
        parse_horizons_time("2026-Dez-08 21:05")


def test_user_time_with_offset_is_converted_to_utc():
    assert parse_user_time_to_utc("2026-12-08T22:00:00+01:00") == datetime(2026, 12, 8, 21, 0)
    assert parse_user_time_to_utc("2026-12-08T22:00:00Z") == datetime(2026, 12, 8, 22, 0)
    assert parse_user_time_to_utc("2026-12-08") == datetime(2026, 12, 8)
    assert format_horizons_time(datetime(2026, 12, 8, 23, 30, tzinfo=timezone.utc)) == "2026-Dec-08 23:30"
