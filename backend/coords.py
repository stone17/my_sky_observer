"""Robust RA/Dec input parsing shared by API endpoints."""
import math
import re
from typing import Tuple, Union

import astropy.units as u
from astropy.coordinates import Angle

Number = Union[int, float]

_PLAIN_NUMBER_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")


class CoordinateParseError(ValueError):
    """Raised for malformed or out-of-range coordinates (maps to HTTP 400)."""


def wrap_ra_deg(ra_deg: float) -> float:
    wrapped = math.fmod(float(ra_deg), 360.0)
    if wrapped < 0:
        wrapped += 360.0
    return 0.0 if wrapped >= 360.0 else wrapped


def _is_plain_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) or (
        isinstance(value, str) and bool(_PLAIN_NUMBER_RE.match(value.strip()))
    )


def parse_ra_deg(value: Union[Number, str]) -> float:
    """RA in degrees. Plain numbers (also numeric strings like "10.68") are DEGREES;
    sexagesimal strings ("00h42m44s", "0 42 44", "0:42:44") are HOURS."""
    try:
        if _is_plain_number(value):
            deg = float(value)
        else:
            text = str(value).strip()
            if not text:
                raise ValueError("empty")
            unit = u.deg if ("d" in text.lower() or "°" in text) else u.hourangle
            deg = Angle(text, unit=unit).to_value(u.deg)
    except Exception as exc:
        raise CoordinateParseError(f"Invalid right ascension: {value!r}") from exc
    if not math.isfinite(deg):
        raise CoordinateParseError(f"Invalid right ascension: {value!r}")
    return wrap_ra_deg(deg)


def parse_dec_deg(value: Union[Number, str]) -> float:
    """Declination in degrees; must lie within [-90, +90]."""
    try:
        if _is_plain_number(value):
            deg = float(value)
        else:
            text = str(value).strip().replace("″", '"').replace("′", "'")
            if not text:
                raise ValueError("empty")
            deg = Angle(text, unit=u.deg).to_value(u.deg)
    except Exception as exc:
        raise CoordinateParseError(f"Invalid declination: {value!r}") from exc
    if not math.isfinite(deg) or deg < -90.0 or deg > 90.0:
        raise CoordinateParseError(f"Declination out of range [-90, 90]: {value!r}")
    return deg


def parse_ra_dec(ra: Union[Number, str], dec: Union[Number, str]) -> Tuple[float, float]:
    return parse_ra_deg(ra), parse_dec_deg(dec)
