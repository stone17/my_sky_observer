import hashlib
import io
import json
import math
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Tuple

import astropy.units as u
import numpy as np
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.wcs import WCS
from PIL import Image

from .config import CACHE_DIR, USER_DATA_DIR, no_console_window_kwargs
from .image_service import _get_sanitized_catalog_lookup, sanitize_cache_object_name

DEG2RAD = math.pi / 180.0
RAD2DEG = 180.0 / math.pi

USER_SKY_PREVIEW_SUBDIR = "_user_sky_previews"
USER_SKY_OVERRIDES_FILE = os.path.join(USER_DATA_DIR, "user_sky_images.json")

SUPPORTED_USER_IMAGE_EXTS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".tif",
    ".tiff",
    ".fits",
    ".fit",
    ".fts",
}
FITS_EXTS = {".fits", ".fit", ".fts"}
TIFF_EXTS = {".tif", ".tiff"}
DIRECT_WEB_EXTS = {".jpg", ".jpeg", ".png", ".webp"}

MAX_PREVIEW_DIM_PX = 2048
# The preview cache is pruned (oldest first) beyond these limits.
MAX_PREVIEW_FILES = 2000
MAX_PREVIEW_BYTES = 2 * 1024 * 1024 * 1024
# 8-bit PIL modes browsers display as-is (and that convert("RGB") maps faithfully)
WEB_SAFE_PIL_MODES = ("RGB", "RGBA", "L", "LA", "P")
MAX_SCANNED_IMAGES = 500


def _wrap_ra_deg(ra: float) -> float:
    val = float(ra) % 360.0
    return val + 360.0 if val < 0.0 else val


def _clamp_dec_deg(dec: float) -> float:
    return max(-89.9999, min(89.9999, float(dec)))


def _make_tangent_basis(ra_deg: float, dec_deg: float) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return orthonormal local tangent basis (T, E, N) at (ra_deg, dec_deg)."""
    if dec_deg >= 89.9999:
        return (
            np.array([0.0, 0.0, 1.0], dtype=np.float64),
            np.array([0.0, 1.0, 0.0], dtype=np.float64),
            np.array([-1.0, 0.0, 0.0], dtype=np.float64),
        )
    if dec_deg <= -89.9999:
        return (
            np.array([0.0, 0.0, -1.0], dtype=np.float64),
            np.array([0.0, 1.0, 0.0], dtype=np.float64),
            np.array([1.0, 0.0, 0.0], dtype=np.float64),
        )
    a = float(ra_deg) * DEG2RAD
    d = float(dec_deg) * DEG2RAD
    sa, ca = math.sin(a), math.cos(a)
    sd, cd = math.sin(d), math.cos(d)
    t_vec = np.array([cd * ca, cd * sa, sd], dtype=np.float64)
    e_vec = np.array([-sa, ca, 0.0], dtype=np.float64)
    n_vec = np.array([-sd * ca, -sd * sa, cd], dtype=np.float64)
    return t_vec, e_vec, n_vec


def compute_linear_wcs_footprint(
    crval_ra_deg: float,
    crval_dec_deg: float,
    crpix1: float,
    crpix2: float,
    cd_matrix: Tuple[Tuple[float, float], Tuple[float, float]],
    width_px: int,
    height_px: int,
    y_origin_bottom: bool = True,
) -> Optional[dict]:
    """
    Project the 5 canonical display-image points (Center, Left, Right, Top, Bottom)
    through a distortion-free linear gnomonic (TAN) WCS matrix onto the celestial sphere.

    Returns consolidated sky placement dict:
      {ra, dec, fov_w, fov_h, rotation_deg, flip_x}
    where rotation_deg is Position Angle of Image-Up East of Celestial North [0, 360).
    """
    if width_px <= 0 or height_px <= 0:
        return None
    if not (math.isfinite(crval_ra_deg) and math.isfinite(crval_dec_deg)):
        return None

    cd11, cd12 = float(cd_matrix[0][0]), float(cd_matrix[0][1])
    cd21, cd22 = float(cd_matrix[1][0]), float(cd_matrix[1][1])
    if not all(math.isfinite(v) for v in (cd11, cd12, cd21, cd22)):
        return None

    det_cd = cd11 * cd22 - cd12 * cd21
    if abs(det_cd) < 1e-18:
        return None

    t0, e0, n0 = _make_tangent_basis(_wrap_ra_deg(crval_ra_deg), _clamp_dec_deg(crval_dec_deg))
    w = float(width_px)
    h = float(height_px)

    def disp_to_unit_ray(xd: float, yd: float) -> np.ndarray:
        p1 = xd + 1.0
        p2 = (h - yd) if y_origin_bottom else (yd + 1.0)
        dp1 = p1 - float(crpix1)
        dp2 = p2 - float(crpix2)
        xi_rad = (cd11 * dp1 + cd12 * dp2) * DEG2RAD
        eta_rad = (cd21 * dp1 + cd22 * dp2) * DEG2RAD
        ray = t0 + xi_rad * e0 + eta_rad * n0
        norm = float(np.linalg.norm(ray))
        return ray / max(norm, 1e-15)

    xc = 0.5 * (w - 1.0)
    yc = 0.5 * (h - 1.0)
    v_center = disp_to_unit_ray(xc, yc)
    v_left = disp_to_unit_ray(-0.5, yc)
    v_right = disp_to_unit_ray(w - 0.5, yc)
    v_top = disp_to_unit_ray(xc, -0.5)
    v_bot = disp_to_unit_ray(xc, h - 0.5)

    ra_c = _wrap_ra_deg(math.atan2(float(v_center[1]), float(v_center[0])) * RAD2DEG)
    dec_c = _clamp_dec_deg(math.asin(max(-1.0, min(1.0, float(v_center[2])))) * RAD2DEG)

    def spherical_angle_deg(a_vec: np.ndarray, b_vec: np.ndarray) -> float:
        cross_norm = float(np.linalg.norm(np.cross(a_vec, b_vec)))
        dot_val = float(np.dot(a_vec, b_vec))
        return math.atan2(cross_norm, dot_val) * RAD2DEG

    fov_w = spherical_angle_deg(v_left, v_right)
    fov_h = spherical_angle_deg(v_top, v_bot)
    if fov_w <= 1e-5 or fov_h <= 1e-5 or fov_w > 175.0 or fov_h > 175.0:
        return None

    _, ec, nc = _make_tangent_basis(ra_c, dec_c)
    up_chord = v_top - v_bot
    left_chord = v_left - v_right

    u_e = float(np.dot(up_chord, ec))
    u_n = float(np.dot(up_chord, nc))
    l_e = float(np.dot(left_chord, ec))
    l_n = float(np.dot(left_chord, nc))

    rotation_deg = (math.atan2(u_e, u_n) * RAD2DEG) % 360.0
    parity_det = l_e * u_n - l_n * u_e
    flip_x = bool(parity_det < 0.0)

    return {
        "ra": round(ra_c, 6),
        "dec": round(dec_c, 6),
        "fov_w": round(fov_w, 5),
        "fov_h": round(fov_h, 5),
        "rotation_deg": round(rotation_deg, 3),
        "flip_x": flip_x,
    }


def _parse_float(val) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        fval = float(val)
        return fval if math.isfinite(fval) else None
    s = str(val).strip().strip("'\"")
    if not s:
        return None
    try:
        fval = float(s)
        return fval if math.isfinite(fval) else None
    except ValueError:
        return None


def _parse_ra_dec_flexible(ra_raw, dec_raw) -> Optional[Tuple[float, float]]:
    """Parse decimal degrees or sexagesimal HMS/DMS coordinates into (ra_deg, dec_deg)."""
    ra_f = _parse_float(ra_raw)
    dec_f = _parse_float(dec_raw)
    if ra_f is not None and dec_f is not None and -90.0 <= dec_f <= 90.0:
        return _wrap_ra_deg(ra_f), _clamp_dec_deg(dec_f)

    if ra_raw is None or dec_raw is None:
        return None
    ra_s = str(ra_raw).strip().strip("'\"")
    dec_s = str(dec_raw).strip().strip("'\"")
    if not ra_s or not dec_s:
        return None
    try:
        has_sexagesimal = any(ch in ra_s for ch in (" ", ":", "h", "H", "m"))
        unit = (u.hourangle, u.deg) if has_sexagesimal else (u.deg, u.deg)
        coord = SkyCoord(ra_s, dec_s, unit=unit)
        return _wrap_ra_deg(float(coord.ra.deg)), _clamp_dec_deg(float(coord.dec.deg))
    except Exception:
        return None


def _extract_cd_from_mapping(
    kv: Dict[str, object],
) -> Optional[Tuple[float, float, float, float, Tuple[Tuple[float, float], Tuple[float, float]]]]:
    """
    Extract (crval_ra, crval_dec, crpix1, crpix2, cd_2x2) from a dictionary of FITS/WCS keywords,
    ignoring SIP polynomial distortion terms.
    """
    crval1 = _parse_float(kv.get("CRVAL1"))
    crval2 = _parse_float(kv.get("CRVAL2"))
    crpix1 = _parse_float(kv.get("CRPIX1"))
    crpix2 = _parse_float(kv.get("CRPIX2"))
    if crval1 is None or crval2 is None or crpix1 is None or crpix2 is None:
        return None

    ctype1 = str(kv.get("CTYPE1", "RA---TAN")).upper()
    ctype2 = str(kv.get("CTYPE2", "DEC--TAN")).upper()
    swapped = ctype1.startswith("DEC") and ctype2.startswith("RA")

    cd11 = _parse_float(kv.get("CD1_1"))
    cd12 = _parse_float(kv.get("CD1_2"))
    cd21 = _parse_float(kv.get("CD2_1"))
    cd22 = _parse_float(kv.get("CD2_2"))

    has_cd = any(v is not None for v in (cd11, cd12, cd21, cd22))
    if has_cd:
        m11 = cd11 if cd11 is not None else 0.0
        m12 = cd12 if cd12 is not None else 0.0
        m21 = cd21 if cd21 is not None else 0.0
        m22 = cd22 if cd22 is not None else 0.0
    else:
        cdelt1 = _parse_float(kv.get("CDELT1"))
        cdelt2 = _parse_float(kv.get("CDELT2"))
        if cdelt1 is None or cdelt2 is None:
            return None

        pc11 = _parse_float(kv.get("PC1_1"))
        pc12 = _parse_float(kv.get("PC1_2"))
        pc21 = _parse_float(kv.get("PC2_1"))
        pc22 = _parse_float(kv.get("PC2_2"))
        if any(v is not None for v in (pc11, pc12, pc21, pc22)):
            p11 = pc11 if pc11 is not None else 1.0
            p12 = pc12 if pc12 is not None else 0.0
            p21 = pc21 if pc21 is not None else 0.0
            p22 = pc22 if pc22 is not None else 1.0
            m11 = cdelt1 * p11
            m12 = cdelt1 * p12
            m21 = cdelt2 * p21
            m22 = cdelt2 * p22
        else:
            crota = _parse_float(kv.get("CROTA2"))
            if crota is None:
                crota = _parse_float(kv.get("CROTA1")) or 0.0
            rho = crota * DEG2RAD
            cos_r = math.cos(rho)
            sin_r = math.sin(rho)
            m11 = cdelt1 * cos_r
            m12 = -cdelt2 * sin_r
            m21 = cdelt1 * sin_r
            m22 = cdelt2 * cos_r

    if swapped:
        crval_ra, crval_dec = crval2, crval1
        cd_mat = ((m21, m22), (m11, m12))
    else:
        crval_ra, crval_dec = crval1, crval2
        cd_mat = ((m11, m12), (m21, m22))

    if not (-90.0 <= crval_dec <= 90.0):
        return None
    return crval_ra, crval_dec, crpix1, crpix2, cd_mat


class MetadataExtractor(ABC):
    """Abstract base class for astrometric sky-image metadata extractors."""

    source_tag: str = "unknown"

    @abstractmethod
    def extract(
        self, filepath: str, width_px: int, height_px: int, context: Optional[dict] = None
    ) -> Optional[dict]:
        """Attempt to extract sky coordinates, FOV, rotation, and parity for filepath."""


class FitsWcsExtractor(MetadataExtractor):
    """Extracts linear TAN WCS or telescope/sensor capture geometry from FITS headers."""

    source_tag = "fits_wcs"

    @staticmethod
    def extract_from_header(
        header: fits.Header,
        width_px: int,
        height_px: int,
        y_origin_bottom: bool = True,
        source_label: str = "fits_wcs",
    ) -> Optional[dict]:
        kv = {str(k).upper(): header[k] for k in header.keys() if k}
        ref_w = int(_parse_float(kv.get("IMAGEW")) or _parse_float(kv.get("NAXIS1")) or width_px)
        ref_h = int(_parse_float(kv.get("IMAGEH")) or _parse_float(kv.get("NAXIS2")) or height_px)
        eff_w = width_px if width_px > 0 else ref_w
        eff_h = height_px if height_px > 0 else ref_h
        if eff_w <= 0 or eff_h <= 0:
            return None

        parsed_cd = _extract_cd_from_mapping(kv)
        if parsed_cd is not None:
            crval_ra, crval_dec, crpix1, crpix2, cd_mat = parsed_cd
            if ref_w > 0 and ref_h > 0 and (ref_w != eff_w or ref_h != eff_h):
                sx = float(ref_w) / float(eff_w)
                sy = float(ref_h) / float(eff_h)
                crpix1 = (crpix1 - 0.5) / sx + 0.5
                crpix2 = (crpix2 - 0.5) / sy + 0.5
                cd_mat = (
                    (cd_mat[0][0] * sx, cd_mat[0][1] * sy),
                    (cd_mat[1][0] * sx, cd_mat[1][1] * sy),
                )
            footprint = compute_linear_wcs_footprint(
                crval_ra_deg=crval_ra,
                crval_dec_deg=crval_dec,
                crpix1=crpix1,
                crpix2=crpix2,
                cd_matrix=cd_mat,
                width_px=eff_w,
                height_px=eff_h,
                y_origin_bottom=y_origin_bottom,
            )
            if footprint is not None:
                footprint["meta_source"] = source_label
                footprint["is_plate_solved"] = True
                obj_name = str(kv.get("OBJECT", "")).strip()
                if obj_name:
                    footprint["target_name"] = obj_name
                return footprint

        # Fallback: Astropy WCS parser (with SIP distortion stripped for pure linear TAN)
        try:
            clean_hdr = header.copy()
            for ctype_key in ("CTYPE1", "CTYPE2"):
                if ctype_key in clean_hdr and isinstance(clean_hdr[ctype_key], str):
                    clean_hdr[ctype_key] = clean_hdr[ctype_key].replace("-SIP", "")
            for sip_key in list(clean_hdr.keys()):
                if re.match(r"^(?:A|B|AP|BP)_(?:ORDER|\d+_\d+)$", str(sip_key).upper()):
                    del clean_hdr[sip_key]
            wcs_obj = WCS(clean_hdr, naxis=2, relax=False)
            if wcs_obj.has_celestial:
                xc = 0.5 * (eff_w - 1.0)
                yc = 0.5 * (eff_h - 1.0)
                top_y = (eff_h - 0.5) if y_origin_bottom else -0.5
                bot_y = -0.5 if y_origin_bottom else (eff_h - 0.5)
                pts_x = np.array([xc, -0.5, eff_w - 0.5, xc, xc], dtype=np.float64)
                pts_y = np.array([yc, yc, yc, top_y, bot_y], dtype=np.float64)
                ras, decs = wcs_obj.wcs_pix2world(pts_x, pts_y, 0)
                if np.all(np.isfinite(ras)) and np.all(np.isfinite(decs)):
                    ra_c = _wrap_ra_deg(float(ras[0]))
                    dec_c = _clamp_dec_deg(float(decs[0]))
                    vecs = []
                    for r_deg, d_deg in zip(ras, decs):
                        ar = float(r_deg) * DEG2RAD
                        dr = float(d_deg) * DEG2RAD
                        cd = math.cos(dr)
                        vecs.append(np.array([cd * math.cos(ar), cd * math.sin(ar), math.sin(dr)]))
                    fov_w = math.atan2(
                        float(np.linalg.norm(np.cross(vecs[1], vecs[2]))),
                        float(np.dot(vecs[1], vecs[2])),
                    ) * RAD2DEG
                    fov_h = math.atan2(
                        float(np.linalg.norm(np.cross(vecs[3], vecs[4]))),
                        float(np.dot(vecs[3], vecs[4])),
                    ) * RAD2DEG
                    if 1e-5 < fov_w < 175.0 and 1e-5 < fov_h < 175.0:
                        _, ec, nc = _make_tangent_basis(ra_c, dec_c)
                        up_c = vecs[3] - vecs[4]
                        left_c = vecs[1] - vecs[2]
                        u_e, u_n = float(np.dot(up_c, ec)), float(np.dot(up_c, nc))
                        l_e, l_n = float(np.dot(left_c, ec)), float(np.dot(left_c, nc))
                        rot = (math.atan2(u_e, u_n) * RAD2DEG) % 360.0
                        return {
                            "ra": round(ra_c, 6),
                            "dec": round(dec_c, 6),
                            "fov_w": round(fov_w, 5),
                            "fov_h": round(fov_h, 5),
                            "rotation_deg": round(rot, 3),
                            "flip_x": bool((l_e * u_n - l_n * u_e) < 0.0),
                            "meta_source": source_label,
                            "is_plate_solved": True,
                        }
        except Exception:
            pass

        # Fallback: Unsolved FITS capture headers (RA/OBJCTRA + DEC/OBJCTDEC + FOCALLEN + XPIXSZ)
        coords = _parse_ra_dec_flexible(
            kv.get("RA") if kv.get("RA") is not None else kv.get("OBJCTRA"),
            kv.get("DEC") if kv.get("DEC") is not None else kv.get("OBJCTDEC"),
        )
        if coords is None:
            coords = _parse_ra_dec_flexible(kv.get("OBJCTRA"), kv.get("OBJCTDEC"))
        if coords is None:
            return None

        focal_mm = _parse_float(kv.get("FOCALLEN"))
        pix_x_um = _parse_float(kv.get("XPIXSZ")) or _parse_float(kv.get("PIXSIZE1"))
        pix_y_um = _parse_float(kv.get("YPIXSZ")) or _parse_float(kv.get("PIXSIZE2")) or pix_x_um
        if pix_x_um is not None and kv.get("XPIXSZ") is None:
            xbin = _parse_float(kv.get("XBINNING")) or 1.0
            ybin = _parse_float(kv.get("YBINNING")) or xbin
            pix_x_um *= xbin
            if pix_y_um is not None:
                pix_y_um *= ybin

        if focal_mm and focal_mm > 0 and pix_x_um and pix_x_um > 0 and pix_y_um and pix_y_um > 0:
            sensor_w_mm = eff_w * pix_x_um * 1e-3
            sensor_h_mm = eff_h * pix_y_um * 1e-3
            fov_w = 2.0 * math.atan(sensor_w_mm / (2.0 * focal_mm)) * RAD2DEG
            fov_h = 2.0 * math.atan(sensor_h_mm / (2.0 * focal_mm)) * RAD2DEG
            rot = (
                _parse_float(kv.get("POSANG"))
                or _parse_float(kv.get("ROTATOR"))
                or _parse_float(kv.get("ANGLE"))
                or 0.0
            ) % 360.0
            out = {
                "ra": round(coords[0], 6),
                "dec": round(coords[1], 6),
                "fov_w": round(fov_w, 5),
                "fov_h": round(fov_h, 5),
                "rotation_deg": round(rot, 3),
                "flip_x": False,
                "meta_source": "fits_header",
                "is_plate_solved": False,
            }
            obj_name = str(kv.get("OBJECT", "")).strip()
            if obj_name:
                out["target_name"] = obj_name
            return out

        return None

    def extract(
        self, filepath: str, width_px: int, height_px: int, context: Optional[dict] = None
    ) -> Optional[dict]:
        ext = os.path.splitext(filepath)[1].lower()
        if ext not in FITS_EXTS:
            return None
        header = (context or {}).get("fits_header")
        if header is not None:
            return self.extract_from_header(header, width_px, height_px, y_origin_bottom=True)
        try:
            with fits.open(filepath, memmap=False) as hdul:
                merged_hdr = fits.Header()
                img_w, img_h = width_px, height_px
                for hdu in hdul:
                    if hdu.header:
                        for card in hdu.header.cards:
                            if card.keyword and card.keyword not in ("", "COMMENT", "HISTORY"):
                                merged_hdr[card.keyword] = card.value
                    if img_w <= 0 and hdu.data is not None and hdu.data.ndim >= 2:
                        img_h, img_w = int(hdu.data.shape[-2]), int(hdu.data.shape[-1])
                return self.extract_from_header(merged_hdr, img_w, img_h, y_origin_bottom=True)
        except Exception as exc:
            print(f"Error reading FITS header from {filepath}: {exc}")
            return None


class SidecarWcsExtractor(MetadataExtractor):
    """Extracts plate-solve WCS from companion .wcs, ASTAP .ini, or .xmp sidecar files."""

    source_tag = "sidecar_wcs"

    @staticmethod
    def parse_wcs_bytes(raw_bytes: bytes, width_px: int, height_px: int) -> Optional[dict]:
        try:
            text = raw_bytes.decode("ascii", errors="ignore")
            hdr = fits.Header.fromstring(text, sep="\n")
            if len(hdr) < 4 and len(text) >= 80:
                hdr = fits.Header.fromstring(text)
        except Exception as exc:
            print(f"Error parsing .wcs sidecar header: {exc}")
            return None

        # Astrometry.net .wcs on top-down JPEGs uses y_origin_bottom=False; ASTAP/FITS uses True
        raw_upper = raw_bytes[:4096].upper()
        is_astrometry_net = b"ASTROMETRY.NET" in raw_upper and b"ASTAP" not in raw_upper
        return FitsWcsExtractor.extract_from_header(
            hdr,
            width_px,
            height_px,
            y_origin_bottom=not is_astrometry_net,
            source_label="sidecar_wcs",
        )

    @staticmethod
    def parse_astap_ini_text(text: str, width_px: int, height_px: int) -> Optional[dict]:
        kv: Dict[str, object] = {}
        ref_w, ref_h = width_px, height_px
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith(("#", ";", "[")) or "=" not in line:
                continue
            key, val = line.split("=", 1)
            k_up = key.strip().upper()
            v_clean = val.split("/")[0].strip() if " / " in val else val.strip()
            kv[k_up] = v_clean
            if k_up == "DIMENSIONS":
                m_dim = re.match(r"^(\d+)\s*[xX,]\s*(\d+)", v_clean)
                if m_dim:
                    ref_w = int(m_dim.group(1))
                    ref_h = int(m_dim.group(2))

        if str(kv.get("PLTSOLVD", "T")).upper().startswith("F"):
            return None

        eff_w = width_px if width_px > 0 else ref_w
        eff_h = height_px if height_px > 0 else ref_h
        parsed_cd = _extract_cd_from_mapping(kv)
        if parsed_cd is None or eff_w <= 0 or eff_h <= 0:
            return None

        crval_ra, crval_dec, crpix1, crpix2, cd_mat = parsed_cd
        if ref_w > 0 and ref_h > 0 and (ref_w != eff_w or ref_h != eff_h):
            sx = float(ref_w) / float(eff_w)
            sy = float(ref_h) / float(eff_h)
            crpix1 = (crpix1 - 0.5) / sx + 0.5
            crpix2 = (crpix2 - 0.5) / sy + 0.5
            cd_mat = (
                (cd_mat[0][0] * sx, cd_mat[0][1] * sy),
                (cd_mat[1][0] * sx, cd_mat[1][1] * sy),
            )

        footprint = compute_linear_wcs_footprint(
            crval_ra_deg=crval_ra,
            crval_dec_deg=crval_dec,
            crpix1=crpix1,
            crpix2=crpix2,
            cd_matrix=cd_mat,
            width_px=eff_w,
            height_px=eff_h,
            y_origin_bottom=True,
        )
        if footprint is not None:
            footprint["meta_source"] = "astap_ini"
            footprint["is_plate_solved"] = True
        return footprint

    def extract(
        self, filepath: str, width_px: int, height_px: int, context: Optional[dict] = None
    ) -> Optional[dict]:
        stem = os.path.splitext(filepath)[0]
        wcs_candidates = [f"{stem}.wcs", f"{filepath}.wcs"]
        for cand in wcs_candidates:
            if os.path.isfile(cand):
                try:
                    with open(cand, "rb") as f:
                        res = self.parse_wcs_bytes(f.read(), width_px, height_px)
                    if res is not None:
                        return res
                except Exception as exc:
                    print(f"Error reading sidecar {cand}: {exc}")

        ini_candidates = [f"{stem}.ini", f"{filepath}.ini"]
        for cand in ini_candidates:
            if os.path.isfile(cand):
                try:
                    with open(cand, "r", encoding="utf-8", errors="ignore") as f:
                        res = self.parse_astap_ini_text(f.read(), width_px, height_px)
                    if res is not None:
                        return res
                except Exception as exc:
                    print(f"Error reading ASTAP sidecar {cand}: {exc}")

        xmp_candidates = [f"{stem}.xmp", f"{filepath}.xmp"]
        for cand in xmp_candidates:
            if os.path.isfile(cand):
                try:
                    with open(cand, "r", encoding="utf-8", errors="ignore") as f:
                        res = XmpAvmExtractor.parse_xmp_xml(f.read(), width_px, height_px)
                    if res is not None:
                        res["meta_source"] = "sidecar_xmp"
                        return res
                except Exception as exc:
                    print(f"Error reading XMP sidecar {cand}: {exc}")

        return None


class XmpAvmExtractor(MetadataExtractor):
    """Extracts embedded AVM (Astronomy Visualization Metadata) and FITS tags from XMP packets."""

    source_tag = "avm_xmp"

    _XMP_START_RE = re.compile(rb"<(?:x:xmpmeta|rdf:RDF)\b", re.IGNORECASE)
    _XMP_END_TAGS = (b"</x:xmpmeta>", b"</rdf:RDF>")

    @classmethod
    def extract_xmp_string_from_bytes(cls, data: bytes) -> Optional[str]:
        m = cls._XMP_START_RE.search(data)
        if not m:
            return None
        start = m.start()
        end = -1
        for end_tag in cls._XMP_END_TAGS:
            idx = data.find(end_tag, start)
            if idx != -1:
                cand_end = idx + len(end_tag)
                if cand_end > end:
                    end = cand_end
        if end == -1:
            return None
        return data[start:end].decode("utf-8", errors="ignore")

    @staticmethod
    def _local_tag(tag: str) -> str:
        if "}" in tag:
            return tag.split("}", 1)[1]
        if ":" in tag:
            return tag.split(":", 1)[1]
        return tag

    @classmethod
    def parse_xmp_xml(cls, xml_text: str, width_px: int, height_px: int) -> Optional[dict]:
        if not xml_text or ("Spatial." not in xml_text and "CRVAL1" not in xml_text):
            return None

        props: Dict[str, List[str]] = {}
        try:
            root = ET.fromstring(xml_text)
            for elem in root.iter():
                for attr_k, attr_v in elem.attrib.items():
                    lk = cls._local_tag(attr_k)
                    if lk.startswith("Spatial.") or lk.upper() in (
                        "CRVAL1",
                        "CRVAL2",
                        "CRPIX1",
                        "CRPIX2",
                        "CD1_1",
                        "CD1_2",
                        "CD2_1",
                        "CD2_2",
                        "CDELT1",
                        "CDELT2",
                        "CROTA2",
                        "CROTA1",
                    ):
                        props[lk] = [s.strip() for s in str(attr_v).split(";") if s.strip()]

                ltag = cls._local_tag(elem.tag)
                if ltag.startswith("Spatial.") or ltag.upper() in (
                    "CRVAL1",
                    "CRVAL2",
                    "CRPIX1",
                    "CRPIX2",
                    "CD1_1",
                    "CD1_2",
                    "CD2_1",
                    "CD2_2",
                    "CDELT1",
                    "CDELT2",
                    "CROTA2",
                    "CROTA1",
                ):
                    seq_vals = [
                        (li.text or "").strip()
                        for li in elem.iter()
                        if cls._local_tag(li.tag) == "li" and (li.text or "").strip()
                    ]
                    if seq_vals:
                        props[ltag] = seq_vals
                    elif elem.text and elem.text.strip():
                        props[ltag] = [
                            s.strip() for s in elem.text.strip().split(";") if s.strip()
                        ]
        except ET.ParseError:
            return None

        # 1. Check embedded FITS WCS tags inside XMP (e.g. PixInsight XMP FITS keywords)
        fits_kv: Dict[str, object] = {}
        for k, vals in props.items():
            ku = k.upper()
            if vals and ku in (
                "CRVAL1",
                "CRVAL2",
                "CRPIX1",
                "CRPIX2",
                "CD1_1",
                "CD1_2",
                "CD2_1",
                "CD2_2",
                "CDELT1",
                "CDELT2",
                "CROTA2",
                "CROTA1",
            ):
                fits_kv[ku] = vals[0]

        ref_dim = props.get("Spatial.ReferenceDimension") or []
        ref_w = int(_parse_float(ref_dim[0]) or width_px) if len(ref_dim) >= 2 else width_px
        ref_h = int(_parse_float(ref_dim[1]) or height_px) if len(ref_dim) >= 2 else height_px
        eff_w = width_px if width_px > 0 else ref_w
        eff_h = height_px if height_px > 0 else ref_h
        if eff_w <= 0 or eff_h <= 0:
            return None

        parsed_fits = _extract_cd_from_mapping(fits_kv)
        if parsed_fits is not None:
            crval_ra, crval_dec, crpix1, crpix2, cd_mat = parsed_fits
            if ref_w > 0 and ref_h > 0 and (ref_w != eff_w or ref_h != eff_h):
                sx = float(ref_w) / float(eff_w)
                sy = float(ref_h) / float(eff_h)
                crpix1 = (crpix1 - 0.5) / sx + 0.5
                crpix2 = (crpix2 - 0.5) / sy + 0.5
                cd_mat = (
                    (cd_mat[0][0] * sx, cd_mat[0][1] * sy),
                    (cd_mat[1][0] * sx, cd_mat[1][1] * sy),
                )
            fp = compute_linear_wcs_footprint(
                crval_ra_deg=crval_ra,
                crval_dec_deg=crval_dec,
                crpix1=crpix1,
                crpix2=crpix2,
                cd_matrix=cd_mat,
                width_px=eff_w,
                height_px=eff_h,
                y_origin_bottom=True,
            )
            if fp is not None:
                fp["meta_source"] = "avm_xmp"
                fp["is_plate_solved"] = True
                return fp

        # 2. Standard AVM 1.1 / 1.2 Spatial.* tags
        ref_val = props.get("Spatial.ReferenceValue") or []
        if len(ref_val) < 2:
            return None
        crval_ra = _parse_float(ref_val[0])
        crval_dec = _parse_float(ref_val[1])
        if crval_ra is None or crval_dec is None or not (-90.0 <= crval_dec <= 90.0):
            return None

        base_w = ref_w if ref_w > 0 else eff_w
        base_h = ref_h if ref_h > 0 else eff_h
        ref_pix = props.get("Spatial.ReferencePixel") or []
        crpix1 = _parse_float(ref_pix[0]) if len(ref_pix) >= 2 else None
        crpix2 = _parse_float(ref_pix[1]) if len(ref_pix) >= 2 else None
        if crpix1 is None or crpix2 is None:
            crpix1 = 0.5 * (base_w + 1.0)
            crpix2 = 0.5 * (base_h + 1.0)

        cd_vals = props.get("Spatial.CDMatrix") or []
        cd_mat = None
        if len(cd_vals) >= 4:
            c11 = _parse_float(cd_vals[0])
            c12 = _parse_float(cd_vals[1])
            c21 = _parse_float(cd_vals[2])
            c22 = _parse_float(cd_vals[3])
            if all(v is not None for v in (c11, c12, c21, c22)):
                cd_mat = ((c11, c12), (c21, c22))

        if cd_mat is None:
            scale_vals = props.get("Spatial.Scale") or []
            if len(scale_vals) < 2:
                return None
            scale_x = _parse_float(scale_vals[0])
            scale_y = _parse_float(scale_vals[1])
            if scale_x is None or scale_y is None or abs(scale_x) < 1e-12 or abs(scale_y) < 1e-12:
                return None
            rot_vals = props.get("Spatial.Rotation") or []
            avm_rot = _parse_float(rot_vals[0]) if rot_vals else 0.0
            # AVM 1.1 specification: Spatial.Rotation = -CROTA2 (PA of +Y axis East of North)
            crota2 = -(avm_rot if avm_rot is not None else 0.0)
            rho = crota2 * DEG2RAD
            cos_r = math.cos(rho)
            sin_r = math.sin(rho)
            cd_mat = (
                (scale_x * cos_r, -scale_y * sin_r),
                (scale_x * sin_r, scale_y * cos_r),
            )

        if base_w > 0 and base_h > 0 and (base_w != eff_w or base_h != eff_h):
            sx = float(base_w) / float(eff_w)
            sy = float(base_h) / float(eff_h)
            crpix1 = (crpix1 - 0.5) / sx + 0.5
            crpix2 = (crpix2 - 0.5) / sy + 0.5
            cd_mat = (
                (cd_mat[0][0] * sx, cd_mat[0][1] * sy),
                (cd_mat[1][0] * sx, cd_mat[1][1] * sy),
            )

        fp = compute_linear_wcs_footprint(
            crval_ra_deg=crval_ra,
            crval_dec_deg=crval_dec,
            crpix1=crpix1,
            crpix2=crpix2,
            cd_matrix=cd_mat,
            width_px=eff_w,
            height_px=eff_h,
            y_origin_bottom=True,
        )
        if fp is not None:
            fp["meta_source"] = "avm_xmp"
            fp["is_plate_solved"] = True
        return fp

    def extract(
        self, filepath: str, width_px: int, height_px: int, context: Optional[dict] = None
    ) -> Optional[dict]:
        ext = os.path.splitext(filepath)[1].lower()
        if ext in FITS_EXTS:
            return None

        xmp_xml = (context or {}).get("xmp_xml")
        if not xmp_xml:
            try:
                fsize = os.path.getsize(filepath)
                with open(filepath, "rb") as f:
                    head = f.read(min(fsize, 512 * 1024))
                    xmp_xml = self.extract_xmp_string_from_bytes(head)
                    if not xmp_xml and fsize > 512 * 1024:
                        f.seek(max(0, fsize - 512 * 1024))
                        tail = f.read()
                        xmp_xml = self.extract_xmp_string_from_bytes(tail)
            except Exception as exc:
                print(f"Error scanning XMP metadata in {filepath}: {exc}")
                return None

        if not xmp_xml:
            return None
        return self.parse_xmp_xml(xmp_xml, width_px, height_px)


class FilenameCatalogExtractor(MetadataExtractor):
    """Fallback extractor matching DSO catalog designators in the filename + active rig FOV."""

    source_tag = "filename"

    _DESIGNATOR_RE = re.compile(
        r"(?:^|[^A-Za-z0-9])("
        r"M\s*\d{1,3}|"
        r"NGC\s*\d{1,4}[A-Za-z]?|"
        r"IC\s*\d{1,4}[A-Za-z]?|"
        r"SH\s*2[\s\-_]*\d{1,3}|"
        r"LDN\s*\d{1,4}|"
        r"LBN\s*\d{1,4}|"
        r"B\s*\d{1,3}|"
        r"VDB\s*\d{1,3}|"
        r"ABELL\s*\d{1,3}|"
        r"C\s*\d{1,3}|"
        r"UGC\s*\d{1,5}"
        r")(?:$|[^A-Za-z0-9])",
        re.IGNORECASE,
    )

    @staticmethod
    def _compute_rig_fov_deg(
        settings: Optional[dict], width_px: int, height_px: int
    ) -> Tuple[float, float]:
        aspect = (
            float(width_px) / float(height_px)
            if (width_px > 0 and height_px > 0)
            else 1.5
        )
        if isinstance(settings, dict):
            tel = settings.get("telescope") or {}
            cam = settings.get("camera") or {}
            fl = _parse_float(tel.get("focal_length"))
            sw = _parse_float(cam.get("sensor_width"))
            sh = _parse_float(cam.get("sensor_height"))
            if fl and fl > 0 and sw and sw > 0 and sh and sh > 0:
                fov_w = 2.0 * math.atan(sw / (2.0 * fl)) * RAD2DEG
                fov_h = 2.0 * math.atan(sh / (2.0 * fl)) * RAD2DEG
                # Preserve sensor major FOV while matching actual cropped/exported aspect ratio
                diag_match = max(fov_w, fov_h)
                if aspect >= 1.0:
                    return round(diag_match, 4), round(diag_match / aspect, 4)
                return round(diag_match * aspect, 4), round(diag_match, 4)
        if aspect >= 1.0:
            return 1.5, round(1.5 / aspect, 4)
        return round(1.5 * aspect, 4), 1.5

    def extract(
        self, filepath: str, width_px: int, height_px: int, context: Optional[dict] = None
    ) -> Optional[dict]:
        stem = os.path.splitext(os.path.basename(filepath))[0]
        cleaned = re.sub(r"[_\-]+", " ", stem)
        m = self._DESIGNATOR_RE.search(cleaned)
        if not m:
            return None

        token = re.sub(r"\s+", "", m.group(1)).upper()
        # Normalize canonical catalog formats used in CatalogManager (e.g. M31 -> M_31, SH2129 -> SH_2-129)
        candidates = [sanitize_cache_object_name(m.group(1).upper())]
        m_prefix = re.match(r"^([A-Z]+)(\d+[A-Z]?)$", token)
        if m_prefix:
            candidates.append(f"{m_prefix.group(1)}_{m_prefix.group(2)}")
            candidates.append(f"{m_prefix.group(1)}{m_prefix.group(2)}")
        m_sh = re.match(r"^SH2[\-_]?(\d+)$", token)
        if m_sh:
            candidates.append(f"SH_2-{m_sh.group(1)}")
            candidates.append(f"Sh2-{m_sh.group(1)}")

        lookup = _get_sanitized_catalog_lookup()
        cat_hit = None
        for cand in candidates:
            cat_hit = lookup.get(cand)
            if cat_hit is not None:
                break
        if cat_hit is None:
            # Case-insensitive fallback scan
            cand_lower = {c.lower() for c in candidates}
            for k, v in lookup.items():
                if k.lower() in cand_lower:
                    cat_hit = v
                    break
        if cat_hit is None:
            return None

        settings = (context or {}).get("settings")
        fov_w, fov_h = self._compute_rig_fov_deg(settings, width_px, height_px)
        return {
            "ra": round(float(cat_hit["ra"]), 6),
            "dec": round(float(cat_hit["dec"]), 6),
            "fov_w": fov_w,
            "fov_h": fov_h,
            "rotation_deg": 0.0,
            "flip_x": False,
            "meta_source": "filename",
            "is_plate_solved": False,
            "needs_review": True,
            "target_name": cat_hit["name"],
        }


def _mtf_curve(x: np.ndarray, midtone: float) -> np.ndarray:
    """PixInsight Midtones Transfer Function MTF(x; m) on [0, 1]."""
    m = max(1e-4, min(0.9999, float(midtone)))
    num = (m - 1.0) * x
    den = (2.0 * m - 1.0) * x - m
    return np.clip(num / np.where(np.abs(den) > 1e-9, den, -1e-9), 0.0, 1.0)


def _astro_array_to_uint8_rgb(raw_arr: np.ndarray) -> np.ndarray:
    """
    Convert 2D mono or 3D RGB astronomical pixel array (uint8, uint16, int16, int32, float)
    into a display-ready (H, W, 3) uint8 RGB array. Preserves existing user stretches while
    automatically applying a color-preserving MTF stretch to linear master stacks.
    """
    arr = np.asarray(raw_arr)
    while arr.ndim > 3 and arr.shape[0] == 1:
        arr = arr[0]
    if arr.ndim == 3:
        if arr.shape[0] in (1, 3, 4) and arr.shape[-1] not in (1, 3, 4):
            arr = np.transpose(arr, (1, 2, 0))
        if arr.shape[2] == 1:
            arr = arr[:, :, 0]
        elif arr.shape[2] >= 3:
            arr = arr[:, :, :3]

    if arr.ndim != 2 and (arr.ndim != 3 or arr.shape[2] != 3):
        raise ValueError(f"Unsupported image array shape: {arr.shape}")

    if arr.dtype == np.uint8:
        if arr.ndim == 2:
            return np.repeat(arr[:, :, None], 3, axis=2)
        return arr

    f = np.nan_to_num(arr.astype(np.float32), nan=0.0, posinf=0.0, neginf=0.0)

    # Normalize to [0, 1] according to native bit-depth or dynamic range
    if arr.dtype == np.uint16:
        norm = f / 65535.0
    elif arr.dtype == np.uint32:
        norm = f / 4294967295.0
    else:
        # Robust range from the 0.1 / 99.9 percentiles of a subsample: a single negative
        # calibration/border pixel (or a hot pixel) must not compress the sky background
        # and defeat the linear-stack detection + MTF stretch below.
        f_step = max(1, int(math.sqrt((f.shape[0] * f.shape[1]) / 250000.0)))
        f_sample = f[::f_step, ::f_step]
        f_min = float(np.percentile(f_sample, 0.1))
        f_max = float(np.percentile(f_sample, 99.9))
        if 0.0 <= f_min and f_max <= 1.05 and f_max > 0.0:
            norm = np.clip(f, 0.0, 1.0)
        elif f_max > f_min:
            norm = np.clip((f - f_min) / (f_max - f_min), 0.0, 1.0)
        else:
            norm = np.zeros_like(f, dtype=np.float32)

    # Sample up to ~120k pixels for instant O(1) percentile/median statistics
    step = max(1, int(math.sqrt((norm.shape[0] * norm.shape[1]) / 120000.0)))
    sample = norm[::step, ::step]
    med = float(np.median(sample))

    # Already nonlinearly stretched image (e.g. exported 16-bit TIFF or stretched FITS)
    if 0.04 <= med <= 0.72:
        u8 = np.clip(norm * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
        if u8.ndim == 2:
            return np.repeat(u8[:, :, None], 3, axis=2)
        return u8

    # Linear astronomical stack -> black-point pedestal + shared RGB gain + MTF stretch
    if norm.ndim == 3:
        ped = np.percentile(sample, 0.25, axis=(0, 1)).astype(np.float32)
        shifted = np.maximum(0.0, norm - ped[None, None, :])
        sample_sh = np.maximum(0.0, sample - ped[None, None, :])
        white = max(float(np.percentile(sample_sh, 99.85)), 1e-6)
        scaled = np.clip(shifted / white, 0.0, 1.0)
        bg_med = float(np.median(np.clip(sample_sh / white, 0.0, 1.0)))
    else:
        ped = float(np.percentile(sample, 0.25))
        white = max(float(np.percentile(sample, 99.85)) - ped, 1e-6)
        scaled = np.clip((norm - ped) / white, 0.0, 1.0)
        bg_med = float(np.median(np.clip((sample - ped) / white, 0.0, 1.0)))

    target_bg = 0.14
    if 1e-5 < bg_med < target_bg:
        # Solve MTF(bg_med; m) = target_bg -> m = bg_med * (target_bg - 1) / (2*target_bg*bg_med - target_bg - bg_med)
        denom = 2.0 * target_bg * bg_med - target_bg - bg_med
        m_param = (bg_med * (target_bg - 1.0)) / denom if abs(denom) > 1e-7 else 0.25
        stretched = _mtf_curve(scaled, m_param)
    else:
        stretched = scaled

    u8 = np.clip(stretched * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
    if u8.ndim == 2:
        return np.repeat(u8[:, :, None], 3, axis=2)
    return u8


class UserImageManager:
    """
    Manages scanning user sky-image folders, extracting WCS/AVM metadata via the
    MetadataExtractor hierarchy, caching web-ready WebP previews, and persisting overrides.
    """

    def __init__(
        self,
        cache_dir: str = CACHE_DIR,
        overrides_file: str = USER_SKY_OVERRIDES_FILE,
    ):
        self.cache_dir = cache_dir
        self.overrides_file = overrides_file
        self.extractors: List[MetadataExtractor] = [
            FitsWcsExtractor(),
            SidecarWcsExtractor(),
            XmpAvmExtractor(),
            FilenameCatalogExtractor(),
        ]
        self._scan_cache: Dict[str, dict] = {}
        self._id_to_file_record: Dict[str, dict] = {}
        # Polled by the UI while a scan runs ("Scanning 12 of 140...").
        self._scan_progress = {"active": False, "current": 0, "total": 0}

    def get_scan_progress(self) -> dict:
        return dict(self._scan_progress)

    @property
    def preview_dir(self) -> str:
        return os.path.abspath(os.path.join(self.cache_dir, USER_SKY_PREVIEW_SUBDIR))

    def load_overrides(self) -> Dict[str, dict]:
        if not os.path.isfile(self.overrides_file):
            return {}
        try:
            with open(self.overrides_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception as exc:
            print(f"Error loading user sky image overrides: {exc}")
            return {}

    def save_override(self, override_key: str, patch: dict) -> dict:
        if not override_key or not isinstance(patch, dict):
            raise ValueError("Invalid override key or patch payload")

        all_overrides = self.load_overrides()
        entry = dict(all_overrides.get(override_key) or {})

        allowed_float = ("ra", "dec", "fov_w", "fov_h", "rotation_deg")
        for fk in allowed_float:
            if fk in patch and patch[fk] is not None:
                val = _parse_float(patch[fk])
                if val is None:
                    raise ValueError(f"Invalid numeric value for '{fk}'")
                if fk == "ra":
                    val = _wrap_ra_deg(val)
                elif fk == "dec":
                    if not (-90.0 <= val <= 90.0):
                        raise ValueError("Declination must be between -90 and +90 degrees")
                    val = _clamp_dec_deg(val)
                elif fk in ("fov_w", "fov_h"):
                    if not (0.005 <= val <= 175.0):
                        raise ValueError(f"{fk} must be between 0.005° and 175°")
                elif fk == "rotation_deg":
                    val = val % 360.0
                entry[fk] = round(val, 6)

        if "flip_x" in patch:
            entry["flip_x"] = bool(patch["flip_x"])
        if "visible" in patch:
            entry["visible"] = bool(patch["visible"])
        if "removed" in patch:
            # Hides the image from the list and Sky View; the file on disk is untouched.
            entry["removed"] = bool(patch["removed"])
        if "label" in patch and isinstance(patch["label"], str):
            entry["label"] = patch["label"].strip()[:120]
        if patch.get("reset_manual"):
            for k in (
                "ra",
                "dec",
                "fov_w",
                "fov_h",
                "rotation_deg",
                "flip_x",
                "manual",
                "solved_source",
            ):
                entry.pop(k, None)
        elif patch.get("solved_source") in ("astap_solved", "skyshot_solved", "astrometry_solved"):
            entry["solved_source"] = str(patch["solved_source"])
            entry.pop("manual", None)
        elif any(k in patch for k in ("ra", "dec", "fov_w", "fov_h", "rotation_deg", "flip_x")):
            entry["manual"] = True
            entry.pop("solved_source", None)

        all_overrides[override_key] = entry
        parent = os.path.dirname(os.path.abspath(self.overrides_file))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = f"{self.overrides_file}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(all_overrides, f, indent=2)
        os.replace(tmp_path, self.overrides_file)
        return entry

    @staticmethod
    def make_override_key(folder_abs: str, filename: str) -> str:
        norm_folder = os.path.normcase(os.path.abspath(folder_abs))
        return f"{norm_folder}::{filename}"

    @staticmethod
    def make_image_id(folder_abs: str, filename: str, mtime_ns: int, fsize: int) -> str:
        raw = f"{os.path.normcase(folder_abs)}|{filename}|{mtime_ns}|{fsize}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]

    def _inspect_and_prepare_file(
        self,
        filepath: str,
        filename: str,
        image_id: str,
        settings: Optional[dict],
    ) -> dict:
        ext = os.path.splitext(filename)[1].lower()
        width_px = 0
        height_px = 0
        context: dict = {"settings": settings}
        preview_path: Optional[str] = None
        needs_preview = ext in FITS_EXTS or ext in TIFF_EXTS

        if ext in FITS_EXTS:
            with fits.open(filepath, memmap=False) as hdul:
                merged_hdr = fits.Header()
                img_hdu = None
                for hdu in hdul:
                    if hdu.header:
                        for card in hdu.header.cards:
                            if card.keyword and card.keyword not in ("", "COMMENT", "HISTORY"):
                                merged_hdr[card.keyword] = card.value
                    # Image HDUs report their shape from the header, so the pixel data is
                    # only read when a preview actually has to be (re)built.
                    if img_hdu is None and hdu.is_image and len(hdu.shape or ()) >= 2:
                        img_hdu = hdu
                if img_hdu is None:
                    raise ValueError("FITS file contains no 2D/3D image HDU")
                height_px = int(img_hdu.shape[-2])
                width_px = int(img_hdu.shape[-1])
                context["fits_header"] = merged_hdr

                os.makedirs(self.preview_dir, exist_ok=True)
                cand_preview = os.path.join(self.preview_dir, f"{image_id}.webp")
                if not os.path.isfile(cand_preview):
                    rgb_u8 = _astro_array_to_uint8_rgb(img_hdu.data)
                    # Standard bottom-up FITS orientation -> flipud so row 0 is y_fits = H
                    rgb_u8 = np.flipud(rgb_u8)
                    pil_im = Image.fromarray(rgb_u8, mode="RGB")
                    if max(pil_im.width, pil_im.height) > MAX_PREVIEW_DIM_PX:
                        pil_im.thumbnail(
                            (MAX_PREVIEW_DIM_PX, MAX_PREVIEW_DIM_PX),
                            Image.Resampling.LANCZOS,
                        )
                    pil_im.save(cand_preview, format="WEBP", quality=88)
                    self.prune_preview_dir()
                preview_path = cand_preview
        else:
            with Image.open(filepath) as im:
                width_px, height_px = int(im.width), int(im.height)
                raw_xmp = im.info.get("XML:com.adobe.xmp") or im.info.get("xmp")
                if isinstance(raw_xmp, bytes):
                    context["xmp_xml"] = raw_xmp.decode("utf-8", errors="ignore")
                elif isinstance(raw_xmp, str):
                    context["xmp_xml"] = raw_xmp

                # Browsers draw whatever we serve on every sky-map frame, so anything larger
                # than the preview size (or in a non-8-bit mode such as 16-bit PNG) is
                # converted to a capped WebP preview.
                if (
                    needs_preview
                    or max(width_px, height_px) > MAX_PREVIEW_DIM_PX
                    or im.mode not in WEB_SAFE_PIL_MODES
                ):
                    os.makedirs(self.preview_dir, exist_ok=True)
                    cand_preview = os.path.join(self.preview_dir, f"{image_id}.webp")
                    if not os.path.isfile(cand_preview):
                        # Palette images hold indices, not intensities: never auto-stretch them.
                        if im.mode in ("RGB", "RGBA", "P"):
                            pil_im = im.convert("RGB")
                        else:
                            rgb_u8 = _astro_array_to_uint8_rgb(np.asarray(im))
                            pil_im = Image.fromarray(rgb_u8, mode="RGB")
                        if max(pil_im.width, pil_im.height) > MAX_PREVIEW_DIM_PX:
                            pil_im.thumbnail(
                                (MAX_PREVIEW_DIM_PX, MAX_PREVIEW_DIM_PX),
                                Image.Resampling.LANCZOS,
                            )
                        pil_im.save(cand_preview, format="WEBP", quality=88)
                        self.prune_preview_dir()
                    preview_path = cand_preview

        extracted: Optional[dict] = None
        for extractor in self.extractors:
            extracted = extractor.extract(filepath, width_px, height_px, context=context)
            if extracted is not None:
                break

        serve_path = preview_path if preview_path else filepath
        base_label = os.path.splitext(filename)[0]
        record = {
            "id": image_id,
            "filename": filename,
            "label": (extracted or {}).get("target_name") or base_label,
            "width_px": width_px,
            "height_px": height_px,
            "serve_path": serve_path,
            "url": f"/api/user-images/file/{image_id}",
            "mapped": extracted is not None,
            "visible": True,
            "ra": (extracted or {}).get("ra"),
            "dec": (extracted or {}).get("dec"),
            "fov_w": (extracted or {}).get("fov_w"),
            "fov_h": (extracted or {}).get("fov_h"),
            "rotation_deg": (extracted or {}).get("rotation_deg", 0.0),
            "flip_x": bool((extracted or {}).get("flip_x", False)),
            "meta_source": (extracted or {}).get("meta_source", "unmapped"),
            "is_plate_solved": bool((extracted or {}).get("is_plate_solved", False)),
            "needs_review": bool((extracted or {}).get("needs_review", extracted is None)),
        }
        return record

    def scan_folder(
        self,
        folder_path: str,
        settings: Optional[dict] = None,
        force_rescan: bool = False,
    ) -> dict:
        cleaned = (folder_path or "").strip()
        if not cleaned:
            self._id_to_file_record.clear()
            return {"folder": "", "images": [], "errors": []}

        folder_abs = os.path.abspath(os.path.expanduser(cleaned))
        if not os.path.exists(folder_abs):
            raise ValueError(f"Selected folder does not exist: {folder_abs}")
        if not os.path.isdir(folder_abs):
            raise ValueError(f"Selected path is not a directory: {folder_abs}")

        if force_rescan:
            self._scan_cache.clear()

        overrides = self.load_overrides()
        entries_meta: List[Tuple[str, str, int, int]] = []
        errors: List[str] = []

        try:
            with os.scandir(folder_abs) as it:
                for entry in it:
                    try:
                        if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                            continue
                        ext = os.path.splitext(entry.name)[1].lower()
                        if ext not in SUPPORTED_USER_IMAGE_EXTS:
                            continue
                        st = entry.stat(follow_symlinks=False)
                        mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
                        entries_meta.append((entry.name, entry.path, mtime_ns, int(st.st_size)))
                    except OSError as exc:
                        print(f"Error stating file {entry.name}: {exc}")
                        errors.append(f"{entry.name}: {exc}")
        except OSError as exc:
            print(f"Error scanning user image folder {folder_abs}: {exc}")
            raise ValueError(f"Cannot read folder '{folder_abs}': {exc}") from exc

        entries_meta.sort(key=lambda item: item[0].lower())
        if len(entries_meta) > MAX_SCANNED_IMAGES:
            errors.append(
                f"Folder contains {len(entries_meta)} images; loaded first {MAX_SCANNED_IMAGES}."
            )
            entries_meta = entries_meta[:MAX_SCANNED_IMAGES]

        active_records: Dict[str, dict] = {}
        images_out: List[dict] = []

        total = len(entries_meta)
        self._scan_progress = {"active": True, "current": 0, "total": total}
        try:
            self._process_scanned_entries(
                entries_meta, folder_abs, settings, overrides, errors, active_records, images_out
            )
        finally:
            self._scan_progress = {"active": False, "current": total, "total": total}

        self._id_to_file_record = active_records
        return {
            "folder": folder_abs,
            "images": images_out,
            "errors": errors,
        }

    def _process_scanned_entries(
        self,
        entries_meta: List[Tuple[str, str, int, int]],
        folder_abs: str,
        settings: Optional[dict],
        overrides: Dict[str, dict],
        errors: List[str],
        active_records: Dict[str, dict],
        images_out: List[dict],
    ) -> None:
        total = len(entries_meta)
        for index, (fname, fpath, mtime_ns, fsize) in enumerate(entries_meta, start=1):
            self._scan_progress = {"active": True, "current": index, "total": total}
            img_id = self.make_image_id(folder_abs, fname, mtime_ns, fsize)
            cached_rec = self._scan_cache.get(img_id)
            if cached_rec is None or not os.path.isfile(cached_rec.get("serve_path", "")):
                try:
                    cached_rec = self._inspect_and_prepare_file(
                        filepath=fpath,
                        filename=fname,
                        image_id=img_id,
                        settings=settings,
                    )
                    self._scan_cache[img_id] = cached_rec
                except Exception as exc:
                    print(f"Error processing user sky image '{fname}': {exc}")
                    errors.append(f"{fname}: {exc}")
                    continue

            ov_key = self.make_override_key(folder_abs, fname)
            ov = overrides.get(ov_key)
            public_item = {
                k: v
                for k, v in cached_rec.items()
                if k != "serve_path"
            }
            public_item["override_key"] = ov_key

            if isinstance(ov, dict):
                if "visible" in ov:
                    public_item["visible"] = bool(ov["visible"])
                if ov.get("removed"):
                    public_item["removed"] = True
                if ov.get("label"):
                    public_item["label"] = ov["label"]
                for fk in ("ra", "dec", "fov_w", "fov_h", "rotation_deg"):
                    if ov.get(fk) is not None:
                        public_item[fk] = ov[fk]
                if "flip_x" in ov:
                    public_item["flip_x"] = bool(ov["flip_x"])
                if ov.get("solved_source") in ("astap_solved", "skyshot_solved", "astrometry_solved"):
                    has_coords = (
                        public_item.get("ra") is not None
                        and public_item.get("dec") is not None
                        and public_item.get("fov_w") is not None
                        and public_item.get("fov_h") is not None
                    )
                    if has_coords:
                        public_item["mapped"] = True
                        public_item["meta_source"] = ov["solved_source"]
                        public_item["is_plate_solved"] = True
                        public_item["needs_review"] = False
                elif ov.get("manual"):
                    has_coords = (
                        public_item.get("ra") is not None
                        and public_item.get("dec") is not None
                        and public_item.get("fov_w") is not None
                        and public_item.get("fov_h") is not None
                    )
                    if has_coords:
                        public_item["mapped"] = True
                        public_item["meta_source"] = "manual"
                        public_item["needs_review"] = False

            active_records[img_id] = {
                "orig_path": fpath,
                "serve_path": cached_rec["serve_path"],
                "folder_abs": folder_abs,
                "filename": fname,
                "width_px": cached_rec.get("width_px", 0),
                "height_px": cached_rec.get("height_px", 0),
                "override_key": ov_key,
            }
            images_out.append(public_item)

    def resolve_served_image_path(self, image_id: str, configured_folder: str) -> Optional[str]:
        """Strictly resolve an active scanned image_id to its validated disk or preview path."""
        if not image_id or not re.match(r"^[a-f0-9]{16,32}$", image_id):
            return None
        rec = self._id_to_file_record.get(image_id)
        if not rec:
            return None

        conf_clean = (configured_folder or "").strip()
        if not conf_clean:
            return None
        conf_abs = os.path.normcase(os.path.abspath(os.path.expanduser(conf_clean)))
        rec_folder = os.path.normcase(os.path.abspath(rec["folder_abs"]))
        if conf_abs != rec_folder:
            return None

        serve_abs = os.path.abspath(rec["serve_path"])
        preview_root = os.path.normcase(self.preview_dir)
        serve_norm = os.path.normcase(serve_abs)

        in_preview = False
        try:
            in_preview = os.path.normcase(os.path.commonpath([preview_root, serve_norm])) == preview_root
        except ValueError:
            in_preview = False

        in_user_folder = False
        try:
            in_user_folder = os.path.normcase(os.path.commonpath([conf_abs, serve_norm])) == conf_abs
        except ValueError:
            in_user_folder = False

        if not (in_preview or in_user_folder):
            return None
        if os.path.islink(serve_abs) or not os.path.isfile(serve_abs):
            return None
        return serve_abs

    def resolve_original_image_info(
        self, image_id: str, configured_folder: str
    ) -> Optional[dict]:
        """Strictly validate and return original disk file metadata for plate-solving."""
        if not image_id or not re.match(r"^[a-f0-9]{16,32}$", image_id):
            return None
        rec = self._id_to_file_record.get(image_id)
        if not rec:
            return None

        conf_clean = (configured_folder or "").strip()
        if not conf_clean:
            return None
        conf_abs = os.path.normcase(os.path.abspath(os.path.expanduser(conf_clean)))
        rec_folder = os.path.normcase(os.path.abspath(rec["folder_abs"]))
        if conf_abs != rec_folder:
            return None

        orig_abs = os.path.abspath(rec.get("orig_path") or "")
        try:
            if (
                os.path.normcase(os.path.commonpath([conf_abs, os.path.normcase(orig_abs)]))
                != conf_abs
            ):
                return None
        except ValueError:
            return None

        if os.path.islink(orig_abs) or not os.path.isfile(orig_abs):
            return None
        return {
            "filepath": orig_abs,
            "filename": rec["filename"],
            "width_px": int(rec.get("width_px") or 0),
            "height_px": int(rec.get("height_px") or 0),
            "override_key": rec["override_key"],
        }

    def convert_uploaded_astro_file(
        self, filename: str, raw_bytes: bytes, settings: Optional[dict] = None
    ) -> dict:
        """
        Convert an uploaded browser-fallback FITS or TIFF file into a cached WebP preview
        and extract its WCS/AVM/filename metadata.
        """
        ext = os.path.splitext(filename)[1].lower()
        if ext not in SUPPORTED_USER_IMAGE_EXTS:
            raise ValueError(f"Unsupported image format: {ext}")

        digest = hashlib.sha256(raw_bytes).hexdigest()[:20]
        os.makedirs(self.preview_dir, exist_ok=True)
        preview_path = os.path.join(self.preview_dir, f"up_{digest}.webp")

        width_px = 0
        height_px = 0
        extracted: Optional[dict] = None

        if ext in FITS_EXTS:
            with fits.open(io.BytesIO(raw_bytes), memmap=False) as hdul:
                merged_hdr = fits.Header()
                img_data = None
                for hdu in hdul:
                    if hdu.header:
                        for card in hdu.header.cards:
                            if card.keyword and card.keyword not in ("", "COMMENT", "HISTORY"):
                                merged_hdr[card.keyword] = card.value
                    if img_data is None and hdu.data is not None and hdu.data.ndim >= 2:
                        img_data = hdu.data
                if img_data is None:
                    raise ValueError("FITS file contains no 2D/3D image HDU")
                height_px = int(img_data.shape[-2])
                width_px = int(img_data.shape[-1])
                if not os.path.isfile(preview_path):
                    rgb_u8 = np.flipud(_astro_array_to_uint8_rgb(img_data))
                    pil_im = Image.fromarray(rgb_u8, mode="RGB")
                    if max(pil_im.width, pil_im.height) > MAX_PREVIEW_DIM_PX:
                        pil_im.thumbnail(
                            (MAX_PREVIEW_DIM_PX, MAX_PREVIEW_DIM_PX),
                            Image.Resampling.LANCZOS,
                        )
                    pil_im.save(preview_path, format="WEBP", quality=88)
                    self.prune_preview_dir()
                extracted = FitsWcsExtractor.extract_from_header(
                    merged_hdr, width_px, height_px, y_origin_bottom=True
                )
        else:
            with Image.open(io.BytesIO(raw_bytes)) as im:
                width_px, height_px = int(im.width), int(im.height)
                raw_xmp = im.info.get("XML:com.adobe.xmp") or im.info.get("xmp")
                xmp_str = (
                    raw_xmp.decode("utf-8", errors="ignore")
                    if isinstance(raw_xmp, bytes)
                    else raw_xmp
                )
                if not xmp_str:
                    xmp_str = XmpAvmExtractor.extract_xmp_string_from_bytes(raw_bytes)
                if xmp_str:
                    extracted = XmpAvmExtractor.parse_xmp_xml(xmp_str, width_px, height_px)

                if not os.path.isfile(preview_path):
                    if im.mode in ("RGB", "RGBA"):
                        pil_im = im.convert("RGB")
                    else:
                        rgb_u8 = _astro_array_to_uint8_rgb(np.asarray(im))
                        pil_im = Image.fromarray(rgb_u8, mode="RGB")
                    if max(pil_im.width, pil_im.height) > MAX_PREVIEW_DIM_PX:
                        pil_im.thumbnail(
                            (MAX_PREVIEW_DIM_PX, MAX_PREVIEW_DIM_PX),
                            Image.Resampling.LANCZOS,
                        )
                    pil_im.save(preview_path, format="WEBP", quality=88)
                    self.prune_preview_dir()

        if extracted is None:
            extracted = FilenameCatalogExtractor().extract(
                filename, width_px, height_px, context={"settings": settings}
            )

        return {
            "id": f"up_{digest}",
            "filename": filename,
            "label": (extracted or {}).get("target_name") or os.path.splitext(filename)[0],
            "width_px": width_px,
            "height_px": height_px,
            "url": f"/api/user-images/preview/up_{digest}",
            "mapped": extracted is not None,
            "visible": True,
            "ra": (extracted or {}).get("ra"),
            "dec": (extracted or {}).get("dec"),
            "fov_w": (extracted or {}).get("fov_w"),
            "fov_h": (extracted or {}).get("fov_h"),
            "rotation_deg": (extracted or {}).get("rotation_deg", 0.0),
            "flip_x": bool((extracted or {}).get("flip_x", False)),
            "meta_source": (extracted or {}).get("meta_source", "unmapped"),
            "is_plate_solved": bool((extracted or {}).get("is_plate_solved", False)),
            "needs_review": bool((extracted or {}).get("needs_review", extracted is None)),
        }

    def prune_preview_dir(
        self, max_files: int = MAX_PREVIEW_FILES, max_bytes: int = MAX_PREVIEW_BYTES
    ) -> int:
        """Delete least-recently-modified previews beyond the count/size caps."""
        try:
            entries = [
                e for e in os.scandir(self.preview_dir)
                if e.is_file(follow_symlinks=False) and e.name.endswith(".webp")
            ]
        except FileNotFoundError:
            return 0
        except OSError as exc:
            print(f"Could not scan preview cache {self.preview_dir}: {exc}")
            return 0
        stats = sorted(
            ((e.path, e.stat(follow_symlinks=False)) for e in entries),
            key=lambda item: item[1].st_mtime,
        )
        total = sum(st.st_size for _, st in stats)
        removed = 0
        while stats and (len(stats) > max_files or total > max_bytes):
            path, st = stats.pop(0)
            try:
                os.remove(path)
                total -= st.st_size
                removed += 1
            except OSError as exc:
                print(f"Could not prune preview {path}: {exc}")
        return removed

    def resolve_upload_preview_path(self, preview_id: str) -> Optional[str]:
        if not preview_id or not re.match(r"^up_[a-f0-9]{16,32}$", preview_id):
            return None
        target = os.path.abspath(os.path.join(self.preview_dir, f"{preview_id}.webp"))
        try:
            if os.path.normcase(os.path.commonpath([self.preview_dir, target])) != os.path.normcase(
                self.preview_dir
            ):
                return None
        except ValueError:
            return None
        return target if os.path.isfile(target) and not os.path.islink(target) else None


def open_native_folder_dialog(initial_dir: str = "") -> dict:
    """
    Attempt to open a native OS folder selection dialog:
      1. Active pywebview window (desktop run.py / PyInstaller exe)
      2. Windows PowerShell STA FolderBrowserDialog (works even when tkinter is excluded)
      3. tkinter filedialog (macOS / Linux / standard Python)
    Returns {"supported": bool, "cancelled": bool, "folder": str}.
    """
    start_dir = (
        os.path.abspath(os.path.expanduser(initial_dir))
        if initial_dir and os.path.isdir(os.path.expanduser(initial_dir))
        else ""
    )

    # 1. Active pywebview desktop window
    try:
        if "webview" in sys.modules:
            import webview

            if getattr(webview, "windows", None) and len(webview.windows) > 0:
                win = webview.windows[0]
                dlg_type = getattr(
                    getattr(webview, "FileDialog", None),
                    "FOLDER",
                    getattr(webview, "FOLDER_DIALOG", 20),
                )
                kwargs = {"directory": start_dir} if start_dir else {}
                res = win.create_file_dialog(dlg_type, **kwargs)
                if not res:
                    return {"supported": True, "cancelled": True, "folder": ""}
                chosen = res[0] if isinstance(res, (list, tuple)) else str(res)
                return {"supported": True, "cancelled": False, "folder": os.path.abspath(chosen)}
    except Exception as exc:
        print(f"pywebview folder dialog unavailable: {exc}")

    # 2. Windows PowerShell STA FolderBrowserDialog (no tkinter required)
    if sys.platform == "win32":
        try:
            ps_script = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
                "$f.Description = 'Select folder containing your astrophotography images'; "
                "$f.ShowNewFolderButton = $false; "
            )
            if start_dir:
                escaped = start_dir.replace("'", "''")
                ps_script += f"$f.SelectedPath = '{escaped}'; "
            ps_script += (
                "$top = New-Object System.Windows.Forms.Form; "
                "$top.TopMost = $true; "
                "$res = $f.ShowDialog($top); "
                "if ($res -eq [System.Windows.Forms.DialogResult]::OK) { "
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                "Write-Output $f.SelectedPath }"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=180,
                **no_console_window_kwargs(),
            )
            if proc.returncode == 0:
                chosen = (proc.stdout or "").strip()
                if chosen:
                    return {
                        "supported": True,
                        "cancelled": False,
                        "folder": os.path.abspath(chosen),
                    }
                return {"supported": True, "cancelled": True, "folder": ""}
        except Exception as exc:
            print(f"Windows FolderBrowserDialog unavailable: {exc}")

    # 3. Cross-platform tkinter fallback (when running with GUI display)
    if sys.platform == "darwin" or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        try:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            root.withdraw()
            try:
                root.attributes("-topmost", True)
            except Exception:
                pass
            chosen = filedialog.askdirectory(
                initialdir=start_dir or None,
                title="Select folder containing your astrophotography images",
            )
            root.destroy()
            if chosen:
                return {"supported": True, "cancelled": False, "folder": os.path.abspath(chosen)}
            return {"supported": True, "cancelled": True, "folder": ""}
        except Exception as exc:
            print(f"tkinter folder dialog unavailable: {exc}")

    return {"supported": False, "cancelled": False, "folder": ""}


user_image_manager = UserImageManager()
