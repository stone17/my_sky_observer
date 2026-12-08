import asyncio
import io
import ipaddress
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx
import numpy as np
from astropy.io import fits
from PIL import Image

from .config import SERVER_MODE, env_flag, no_console_window_kwargs
from .astap_download import MANAGED_ASTAP_DIR, find_star_database_dir
from .skyshot_index_download import BUNDLED_SKYSHOT_DIR, DEFAULT_INDEX_ROOT
from .user_images_service import (
    FITS_EXTS,
    FilenameCatalogExtractor,
    FitsWcsExtractor,
    SidecarWcsExtractor,
    _astro_array_to_uint8_rgb,
    _clamp_dec_deg,
    _parse_float,
    _wrap_ra_deg,
)


def normalize_plate_solver_settings(settings: dict) -> dict:
    """Ensure settings['plate_solver'] has normalized keys and safe defaults."""
    raw = settings.get("plate_solver")
    cfg = dict(raw) if isinstance(raw, dict) else {}
    cfg["astap_path"] = str(cfg.get("astap_path") or "").strip()
    cfg["skyshot_path"] = str(cfg.get("skyshot_path") or "").strip()
    cfg["skyshot_index_path"] = str(cfg.get("skyshot_index_path") or "").strip()
    cfg["astrometry_api_key"] = str(cfg.get("astrometry_api_key") or "").strip()
    api_url = str(cfg.get("astrometry_api_url") or "https://nova.astrometry.net").strip()
    cfg["astrometry_api_url"] = api_url.rstrip("/") or "https://nova.astrometry.net"
    try:
        cfg["timeout_sec"] = max(10, min(300, int(cfg.get("timeout_sec") or 120)))
    except (TypeError, ValueError):
        cfg["timeout_sec"] = 120
    settings["plate_solver"] = cfg
    return cfg


def _private_solver_urls_allowed() -> bool:
    """Loopback/LAN solver URLs (e.g. a local astrometry.net "ansvr") are fine for the
    desktop app. A network-exposed server (MSO_SERVER_MODE) must opt in explicitly."""
    return (not SERVER_MODE) or env_flag("MSO_ALLOW_PRIVATE_SOLVER_URL")


def _resolve_host_ips(host: str) -> List[ipaddress._BaseAddress]:
    try:
        return [ipaddress.ip_address(host.strip("[]"))]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, OSError):
        return []  # unresolvable now; the request itself will fail later
    ips = []
    for info in infos:
        try:
            ips.append(ipaddress.ip_address(info[4][0].split("%", 1)[0]))
        except ValueError:
            continue
    return ips


def validate_astrometry_api_url(raw_url: str) -> str:
    """Validate the Astrometry.net endpoint URL.

    Rejects non-http(s) schemes, embedded credentials, and hosts that resolve to
    link-local (cloud metadata), multicast, unspecified or reserved addresses. Loopback
    and private LAN addresses are only accepted outside server mode (or with
    MSO_ALLOW_PRIVATE_SOLVER_URL=1).
    """
    cleaned = str(raw_url or "https://nova.astrometry.net").strip().rstrip("/")
    if not cleaned:
        return "https://nova.astrometry.net"
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Invalid Astrometry.net API URL: {raw_url!r}")
    if parsed.username or parsed.password:
        raise ValueError("Astrometry.net API URL must not embed credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("Astrometry.net API URL must not contain a query or fragment")

    for ip in _resolve_host_ips(parsed.hostname):
        mapped = getattr(ip, "ipv4_mapped", None) or ip
        if (
            mapped.is_link_local
            or mapped.is_multicast
            or mapped.is_unspecified
            or mapped.is_reserved
        ):
            raise ValueError(
                f"Astrometry.net API URL host {parsed.hostname!r} resolves to a disallowed address ({ip})"
            )
        if (mapped.is_loopback or mapped.is_private) and not _private_solver_urls_allowed():
            raise ValueError(
                "Astrometry.net API URL points to a local/private address, which is disabled in "
                "server mode (set MSO_ALLOW_PRIVATE_SOLVER_URL=1 to allow)."
            )
    return cleaned


def is_local_solver_url(base_url: str) -> bool:
    host = (urlparse(base_url).hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _prepare_image_for_solving(
    filepath: Optional[str] = None,
    raw_bytes: Optional[bytes] = None,
    filename: str = "image.jpg",
    max_dim_px: int = 1600,
    output_format: str = "JPEG",
) -> Tuple[bytes, int, int, int, int]:
    """
    Decode a disk file or raw bytes (.fits, .tif, .png, .jpg, .webp), stretch if linear FITS/16-bit,
    and encode as an 8-bit RGB JPEG or PNG suitable for plate-solving.
    Returns (encoded_bytes, orig_width, orig_height, out_width, out_height).
    """
    ext = os.path.splitext(filepath or filename)[1].lower()

    if ext in FITS_EXTS:
        if filepath:
            hdul_ctx = fits.open(filepath, memmap=False)
        else:
            hdul_ctx = fits.open(io.BytesIO(raw_bytes or b""), memmap=False)
        with hdul_ctx as hdul:
            img_data = None
            for hdu in hdul:
                if hdu.data is not None and hdu.data.ndim >= 2:
                    img_data = hdu.data
                    break
            if img_data is None:
                raise ValueError("FITS file contains no 2D/3D image HDU")
            orig_h = int(img_data.shape[-2])
            orig_w = int(img_data.shape[-1])
            rgb_u8 = np.flipud(_astro_array_to_uint8_rgb(img_data))
            pil_im = Image.fromarray(rgb_u8, mode="RGB")
    else:
        src = filepath if filepath else io.BytesIO(raw_bytes or b"")
        with Image.open(src) as im:
            orig_w, orig_h = int(im.width), int(im.height)
            if im.mode in ("RGB", "RGBA", "L"):
                pil_im = im.convert("RGB")
            else:
                rgb_u8 = _astro_array_to_uint8_rgb(np.asarray(im))
                pil_im = Image.fromarray(rgb_u8, mode="RGB")

    if max_dim_px > 0 and max(pil_im.width, pil_im.height) > max_dim_px:
        pil_im.thumbnail((max_dim_px, max_dim_px), Image.Resampling.LANCZOS)

    out_w, out_h = int(pil_im.width), int(pil_im.height)
    buf = io.BytesIO()
    if output_format.upper() == "PNG":
        pil_im.save(buf, format="PNG")
    else:
        pil_im.save(buf, format="JPEG", quality=92)
    return buf.getvalue(), orig_w, orig_h, out_w, out_h


class PlateSolver(ABC):
    """Abstract base class for local and remote astrometric plate solvers."""

    solver_id: str = "base"

    @abstractmethod
    def get_status(self, settings: Optional[dict] = None) -> dict:
        """Return availability and configuration status for this solver."""

    @abstractmethod
    async def solve_file(
        self,
        filepath: str,
        width_px: int = 0,
        height_px: int = 0,
        settings: Optional[dict] = None,
        hints: Optional[dict] = None,
    ) -> dict:
        """Plate-solve a file on disk and return linear TAN sky placement dict."""

    @abstractmethod
    async def solve_bytes(
        self,
        filename: str,
        raw_bytes: bytes,
        settings: Optional[dict] = None,
        hints: Optional[dict] = None,
    ) -> dict:
        """Plate-solve uploaded image bytes and return linear TAN sky placement dict."""

    @staticmethod
    def build_ConsolidatedHints(
        filename: str,
        width_px: int,
        height_px: int,
        settings: Optional[dict],
        explicit_hints: Optional[dict],
    ) -> dict:
        """Consolidate explicit user hints, filename DSO match, and active equipment FOV."""
        h_in = explicit_hints if isinstance(explicit_hints, dict) else {}
        ra = _parse_float(h_in.get("ra"))
        dec = _parse_float(h_in.get("dec"))
        fov_w = _parse_float(h_in.get("fov_w"))
        fov_h = _parse_float(h_in.get("fov_h"))
        radius = _parse_float(h_in.get("radius")) or 35.0
        blind_fallback = h_in.get("blind_fallback", True) is not False

        if (ra is None or dec is None) and filename:
            fn_hit = FilenameCatalogExtractor().extract(
                filename, width_px, height_px, context={"settings": settings}
            )
            if fn_hit is not None:
                if ra is None:
                    ra = fn_hit.get("ra")
                if dec is None:
                    dec = fn_hit.get("dec")
                if fov_h is None:
                    fov_h = fn_hit.get("fov_h")
                if fov_w is None:
                    fov_w = fn_hit.get("fov_w")

        if fov_h is None and width_px > 0 and height_px > 0:
            rig_w, rig_h = FilenameCatalogExtractor._compute_rig_fov_deg(
                settings, width_px, height_px
            )
            fov_w = fov_w or rig_w
            fov_h = rig_h

        return {
            "ra": _wrap_ra_deg(ra) if ra is not None else None,
            "dec": _clamp_dec_deg(dec) if (dec is not None and -90.0 <= dec <= 90.0) else None,
            "fov_w": fov_w if (fov_w is not None and 0.01 <= fov_w <= 170.0) else None,
            "fov_h": fov_h if (fov_h is not None and 0.01 <= fov_h <= 170.0) else None,
            "radius": max(1.0, min(180.0, radius)),
            "blind_fallback": blind_fallback,
        }


class AstapCliSolver(PlateSolver):
    """Local offline plate-solver invoking ASTAP CLI (astap_cli / astap)."""

    solver_id = "astap"

    @staticmethod
    def resolve_executable(settings: Optional[dict] = None) -> Optional[str]:
        ps_cfg = (settings or {}).get("plate_solver") or {}
        configured = str(
            ps_cfg.get("astap_path") or (settings or {}).get("astap_path") or ""
        ).strip()
        if configured:
            expanded = os.path.abspath(os.path.expanduser(configured))
            if os.path.isfile(expanded):
                return expanded
            if os.path.isdir(expanded):
                for bin_name in ("astap_cli.exe", "astap.exe", "astap_cli", "astap"):
                    cand = os.path.join(expanded, bin_name)
                    if os.path.isfile(cand):
                        return cand

        # Installed by "Download ASTAP" in Plate Solving Settings (CLI + star database).
        for bin_name in ("astap_cli.exe", "astap_cli"):
            cand = os.path.join(MANAGED_ASTAP_DIR, bin_name)
            if os.path.isfile(cand):
                return cand

        for cmd in ("astap_cli", "astap"):
            found = shutil.which(cmd)
            if found and os.path.isfile(found):
                return os.path.abspath(found)

        candidates: List[str] = []
        if sys.platform == "win32":
            prog_files = [
                os.environ.get("ProgramFiles", r"C:\Program Files"),
                os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                r"C:\ASTAP",
            ]
            for base in prog_files:
                if not base:
                    continue
                astap_dir = base if base.lower().endswith("astap") else os.path.join(base, "ASTAP")
                candidates.append(os.path.join(astap_dir, "astap_cli.exe"))
                candidates.append(os.path.join(astap_dir, "astap.exe"))
        elif sys.platform == "darwin":
            candidates.extend(
                [
                    "/Applications/ASTAP.app/Contents/MacOS/astap_cli",
                    "/Applications/ASTAP.app/Contents/MacOS/astap",
                    "/usr/local/bin/astap_cli",
                    "/usr/local/bin/astap",
                ]
            )
        else:
            candidates.extend(
                [
                    "/opt/astap/astap_cli",
                    "/opt/astap/astap",
                    "/usr/bin/astap_cli",
                    "/usr/bin/astap",
                    "/usr/local/bin/astap_cli",
                ]
            )

        for cand in candidates:
            if os.path.isfile(cand):
                return os.path.abspath(cand)
        return None

    def get_status(self, settings: Optional[dict] = None) -> dict:
        exe = self.resolve_executable(settings)
        db_dir = find_star_database_dir(exe) if exe else None
        return {
            "available": exe is not None,
            "executable": exe or "",
            # Only known when the database sits next to the executable (the usual
            # Windows / in-app layout); system installs may keep it elsewhere.
            "database_path": db_dir or "",
        }

    @staticmethod
    def _extract_ini_warning(ini_path: str) -> str:
        if not os.path.isfile(ini_path):
            return ""
        notes: List[str] = []
        try:
            with open(ini_path, "r", encoding="utf-8", errors="ignore") as f:
                for raw_line in f:
                    line = raw_line.strip()
                    if line.upper().startswith(("ERROR=", "WARNING=")):
                        val = line.split("=", 1)[1].strip()
                        if val:
                            notes.append(val)
        except Exception:
            pass
        return " ".join(notes).strip()

    def _run_astap_sync(
        self,
        exe_path: str,
        input_filepath: str,
        orig_w: int,
        orig_h: int,
        hints: dict,
        timeout_sec: int,
    ) -> dict:
        # ASTAP's built-in default database folder is platform specific (e.g.
        # /opt/astap on Linux), so point it at a database found next to the executable.
        db_dir = find_star_database_dir(exe_path)
        db_args = ["-d", db_dir] if db_dir else []
        with tempfile.TemporaryDirectory(prefix="skyobs_astap_") as tmpdir:
            ext = os.path.splitext(input_filepath)[1].lower()
            staged_input = input_filepath

            # Convert WebP (unsupported natively by ASTAP) into a lossless temp PNG
            if ext == ".webp":
                png_bytes, _, _, _, _ = _prepare_image_for_solving(
                    filepath=input_filepath, max_dim_px=0, output_format="PNG"
                )
                staged_input = os.path.join(tmpdir, "input.png")
                with open(staged_input, "wb") as f:
                    f.write(png_bytes)

            attempts: List[List[str]] = []
            ra = hints.get("ra")
            dec = hints.get("dec")
            fov_h = hints.get("fov_h")
            radius = hints.get("radius") or 35.0

            # Pass 1: Fast hinted solve when FOV (and optionally RA/Dec) are available
            if fov_h is not None:
                cmd1 = [exe_path, "-f", staged_input, "-wcs", "-fov", f"{fov_h:.4f}"]
                if ra is not None and dec is not None:
                    cmd1.extend(
                        [
                            "-ra",
                            f"{ra / 15.0:.6f}",
                            "-spd",
                            f"{dec + 90.0:.6f}",
                            "-r",
                            f"{radius:.1f}",
                        ]
                    )
                else:
                    cmd1.extend(["-r", "180"])
                attempts.append(cmd1)

            # Pass 2: Auto-FOV (-fov 0) fallback for cropped / different-lens images
            if hints.get("blind_fallback", True) or not attempts:
                cmd2 = [exe_path, "-f", staged_input, "-wcs", "-fov", "0"]
                if ra is not None and dec is not None:
                    cmd2.extend(
                        [
                            "-ra",
                            f"{ra / 15.0:.6f}",
                            "-spd",
                            f"{dec + 90.0:.6f}",
                            "-r",
                            f"{max(radius, 45.0):.1f}",
                        ]
                    )
                else:
                    cmd2.extend(["-r", "180"])
                attempts.append(cmd2)

            last_warning = ""
            for idx, base_cmd in enumerate(attempts):
                out_base = os.path.join(tmpdir, f"solve_{idx}")
                cmd = [*base_cmd, *db_args, "-o", out_base]
                try:
                    subprocess.run(
                        cmd,
                        capture_output=True,
                        text=True,
                        timeout=max(15, timeout_sec),
                        check=False,
                        **no_console_window_kwargs(),
                    )
                except subprocess.TimeoutExpired as exc:
                    raise ValueError(
                        f"ASTAP timed out after {timeout_sec}s while solving image."
                    ) from exc
                except OSError as exc:
                    raise ValueError(f"Failed to launch ASTAP '{exe_path}': {exc}") from exc

                wcs_path = f"{out_base}.wcs"
                ini_path = f"{out_base}.ini"

                if os.path.isfile(wcs_path):
                    with open(wcs_path, "rb") as wf:
                        parsed = SidecarWcsExtractor.parse_wcs_bytes(
                            wf.read(), orig_w, orig_h
                        )
                    if parsed is not None:
                        parsed["meta_source"] = "astap_solved"
                        parsed["is_plate_solved"] = True
                        return parsed

                if os.path.isfile(ini_path):
                    with open(ini_path, "r", encoding="utf-8", errors="ignore") as inf:
                        ini_text = inf.read()
                    parsed_ini = SidecarWcsExtractor.parse_astap_ini_text(
                        ini_text, orig_w, orig_h
                    )
                    if parsed_ini is not None:
                        parsed_ini["meta_source"] = "astap_solved"
                        parsed_ini["is_plate_solved"] = True
                        return parsed_ini
                    warn = self._extract_ini_warning(ini_path)
                    if warn:
                        last_warning = warn

            detail = f" ({last_warning})" if last_warning else ""
            raise ValueError(
                f"ASTAP could not plate-solve this image{detail}. "
                "For heavily stretched or cropped photos, try Astrometry.net or Align on Sky."
            )

    async def solve_file(
        self,
        filepath: str,
        width_px: int = 0,
        height_px: int = 0,
        settings: Optional[dict] = None,
        hints: Optional[dict] = None,
    ) -> dict:
        exe = self.resolve_executable(settings)
        if not exe:
            raise ValueError(
                "ASTAP executable was not found. Install ASTAP or set the ASTAP path in Plate Solving Settings."
            )
        if not os.path.isfile(filepath):
            raise ValueError(f"Image file not found: {filepath}")

        w, h = width_px, height_px
        if w <= 0 or h <= 0:
            _, w, h, _, _ = await asyncio.to_thread(
                _prepare_image_for_solving, filepath, None, os.path.basename(filepath), 256
            )

        ps_cfg = normalize_plate_solver_settings(dict(settings or {}))
        merged_hints = self.build_ConsolidatedHints(
            os.path.basename(filepath), w, h, settings, hints
        )
        return await asyncio.to_thread(
            self._run_astap_sync,
            exe,
            filepath,
            w,
            h,
            merged_hints,
            ps_cfg["timeout_sec"],
        )

    async def solve_bytes(
        self,
        filename: str,
        raw_bytes: bytes,
        settings: Optional[dict] = None,
        hints: Optional[dict] = None,
    ) -> dict:
        exe = self.resolve_executable(settings)
        if not exe:
            raise ValueError(
                "ASTAP executable was not found. Install ASTAP or set the ASTAP path in Plate Solving Settings."
            )
        ext = os.path.splitext(filename)[1].lower()
        with tempfile.TemporaryDirectory(prefix="skyobs_astap_up_") as tmpdir:
            if ext in FITS_EXTS:
                staged = os.path.join(tmpdir, f"upload{ext}")
                with open(staged, "wb") as f:
                    f.write(raw_bytes)
                _, orig_w, orig_h, _, _ = await asyncio.to_thread(
                    _prepare_image_for_solving, staged, None, filename, 256
                )
            else:
                png_bytes, orig_w, orig_h, _, _ = await asyncio.to_thread(
                    _prepare_image_for_solving, None, raw_bytes, filename, 0, "PNG"
                )
                staged = os.path.join(tmpdir, "upload.png")
                with open(staged, "wb") as f:
                    f.write(png_bytes)

            ps_cfg = normalize_plate_solver_settings(dict(settings or {}))
            merged_hints = self.build_ConsolidatedHints(
                filename, orig_w, orig_h, settings, hints
            )
            return await asyncio.to_thread(
                self._run_astap_sync,
                exe,
                staged,
                orig_w,
                orig_h,
                merged_hints,
                ps_cfg["timeout_sec"],
            )


class SkyshotCliSolver(PlateSolver):
    """Fast offline blind plate-solver invoking the Skyshot CLI (github.com/ashtree74/skyshot-solver).

    Skyshot needs a separately downloaded index directory (e.g. the "Full learned" bundle).
    It solves FITS/PNG/JPEG/TIFF natively and needs no position or scale hint; a known
    rig FOV is used only to narrow a first pass, followed by a blind pass.
    """

    solver_id = "skyshot"

    NATIVE_EXTS = (".fits", ".fit", ".fts", ".png", ".jpg", ".jpeg", ".tif", ".tiff")
    # Per-pass search budget handed to Skyshot (--deadline-ms). Its own default is 2 s,
    # tuned for raw frames; stretched/processed user photos benefit from more headroom.
    DEADLINE_MS = 10000

    @staticmethod
    def resolve_executable(settings: Optional[dict] = None) -> Optional[str]:
        ps_cfg = (settings or {}).get("plate_solver") or {}
        names = ("skyshot.exe", "skyshot") if sys.platform == "win32" else ("skyshot",)
        configured = str(ps_cfg.get("skyshot_path") or "").strip()
        if configured:
            expanded = os.path.abspath(os.path.expanduser(configured))
            if os.path.isfile(expanded):
                return expanded
            if os.path.isdir(expanded):
                for sub in ("", os.path.join("target", "release")):
                    for bin_name in names:
                        cand = os.path.join(expanded, sub, bin_name)
                        if os.path.isfile(cand):
                            return cand

        # Built from the pinned commit and bundled into the desktop app by build_exe.py.
        for bin_name in names:
            cand = os.path.join(BUNDLED_SKYSHOT_DIR, bin_name)
            if os.path.isfile(cand):
                return cand

        found = shutil.which("skyshot")
        if found and os.path.isfile(found):
            return os.path.abspath(found)

        # `cargo install --path .` puts the binary in ~/.cargo/bin, often not on the app's PATH
        cargo_home = os.environ.get("CARGO_HOME") or os.path.join(os.path.expanduser("~"), ".cargo")
        for bin_name in names:
            cand = os.path.join(cargo_home, "bin", bin_name)
            if os.path.isfile(cand):
                return os.path.abspath(cand)
        return None

    @staticmethod
    def _find_index_dir(root: str) -> Optional[str]:
        """Locate a Skyshot index (a directory holding manifest.json) at or under `root`.

        Accepts the index itself, a bundle installed by tools/fetch_data.py (`<dest>/index`),
        or a folder of such bundles (e.g. a Docker volume); the newest-named bundle wins.
        """
        if not os.path.isdir(root):
            return None
        candidates = [root, os.path.join(root, "index")]
        try:
            subdirs = sorted(
                (e.path for e in os.scandir(root) if e.is_dir() and not e.name.startswith(".")),
                reverse=True,
            )
        except OSError:
            subdirs = []
        candidates.extend(os.path.join(d, "index") for d in subdirs)
        for cand in candidates:
            if not os.path.isfile(os.path.join(cand, "manifest.json")):
                continue
            # A bundle still being installed (or a failed install) carries .incomplete.
            bundle = os.path.dirname(cand) if os.path.basename(cand) == "index" else cand
            if os.path.exists(os.path.join(bundle, ".incomplete")):
                continue
            return cand
        return None

    @classmethod
    def resolve_index(cls, settings: Optional[dict] = None) -> Optional[str]:
        """Index from Plate Solving Settings, else MSO_SKYSHOT_INDEX (set by the operator,
        e.g. in Docker, where server mode blocks changing the path through the API), else
        the folder the in-app downloader uses (<user data dir>/skyshot-index)."""
        ps_cfg = (settings or {}).get("plate_solver") or {}
        configured = str(ps_cfg.get("skyshot_index_path") or "").strip()
        if not configured:
            configured = os.environ.get("MSO_SKYSHOT_INDEX", "").strip()
        if not configured:
            return cls._find_index_dir(DEFAULT_INDEX_ROOT)
        return cls._find_index_dir(os.path.abspath(os.path.expanduser(configured)))

    def get_status(self, settings: Optional[dict] = None) -> dict:
        exe = self.resolve_executable(settings)
        index = self.resolve_index(settings)
        return {
            "available": exe is not None and index is not None,
            "executable": exe or "",
            "index_path": index or "",
        }

    def _require_setup(self, settings: Optional[dict]) -> Tuple[str, str]:
        exe = self.resolve_executable(settings)
        if not exe:
            raise ValueError(
                "Skyshot executable was not found. Build/install skyshot-solver or set the "
                "Skyshot path in Plate Solving Settings."
            )
        index = self.resolve_index(settings)
        if not index:
            raise ValueError(
                "Skyshot index was not found (no manifest.json in the configured folder). "
                "Use \"Download Skyshot Index\" in Plate Solving Settings, or download it with "
                "tools/fetch_data.py --preset full and set its folder there (or MSO_SKYSHOT_INDEX)."
            )
        return exe, index

    @staticmethod
    def _fov_range(hints: dict) -> Optional[Tuple[float, float]]:
        """Skyshot's --min-fov/--max-fov bound the long-side field of view in degrees."""
        known = [f for f in (hints.get("fov_w"), hints.get("fov_h")) if f]
        if not known:
            return None
        fov_long = max(known)
        lo = max(0.1, fov_long / 2.0)
        hi = min(90.0, fov_long * 2.0)
        return (lo, hi) if lo < hi else None

    def _run_skyshot_sync(
        self,
        exe_path: str,
        index_path: str,
        input_filepath: str,
        orig_w: int,
        orig_h: int,
        hints: dict,
        timeout_sec: int,
    ) -> dict:
        with tempfile.TemporaryDirectory(prefix="skyobs_skyshot_") as tmpdir:
            ext = os.path.splitext(input_filepath)[1].lower()
            staged_input = input_filepath
            if ext not in self.NATIVE_EXTS:
                png_bytes, _, _, _, _ = _prepare_image_for_solving(
                    filepath=input_filepath, max_dim_px=0, output_format="PNG"
                )
                staged_input = os.path.join(tmpdir, "input.png")
                with open(staged_input, "wb") as f:
                    f.write(png_bytes)
            # Skyshot measures pixel y along the file's row order: bottom-up for FITS,
            # top-down for PNG/JPEG/TIFF.
            y_origin_bottom = os.path.splitext(staged_input)[1].lower() in FITS_EXTS

            attempts: List[List[str]] = []
            fov_range = self._fov_range(hints)
            if fov_range is not None:
                attempts.append(
                    ["--min-fov", f"{fov_range[0]:.4f}", "--max-fov", f"{fov_range[1]:.4f}"]
                )
            if hints.get("blind_fallback", True) or not attempts:
                attempts.append([])

            last_reason = ""
            for idx, extra in enumerate(attempts):
                wcs_path = os.path.join(tmpdir, f"solve_{idx}.wcs")
                cmd = [
                    exe_path,
                    "solve",
                    staged_input,
                    "--index",
                    index_path,
                    "--wcs",
                    wcs_path,
                    "--deadline-ms",
                    str(self.DEADLINE_MS),
                    *extra,
                ]
                try:
                    proc = subprocess.run(
                        cmd,
                        capture_output=True,
                        text=True,
                        timeout=max(15, timeout_sec),
                        check=False,
                        **no_console_window_kwargs(),
                    )
                except subprocess.TimeoutExpired as exc:
                    raise ValueError(
                        f"Skyshot timed out after {timeout_sec}s while solving image."
                    ) from exc
                except OSError as exc:
                    raise ValueError(f"Failed to launch Skyshot '{exe_path}': {exc}") from exc

                if proc.returncode not in (0, 1):
                    detail = (proc.stderr or "").strip().splitlines()
                    raise ValueError(
                        "Skyshot failed"
                        + (f": {detail[-1]}" if detail else f" (exit code {proc.returncode})")
                    )

                solution: dict = {}
                try:
                    envelope = json.loads(proc.stdout or "{}")
                    if isinstance(envelope, dict) and isinstance(envelope.get("solution"), dict):
                        solution = envelope["solution"]
                except json.JSONDecodeError:
                    pass

                if proc.returncode == 0 and os.path.isfile(wcs_path):
                    parsed = self._parse_wcs_file(
                        wcs_path, solution, orig_w, orig_h, y_origin_bottom
                    )
                    if parsed is not None:
                        return parsed

                status = str(solution.get("status") or "unsolved")
                reason = str(solution.get("reason") or "").strip()
                last_reason = f"{status}: {reason}" if reason else status

            detail = f" ({last_reason})" if last_reason else ""
            raise ValueError(
                f"Skyshot could not plate-solve this image{detail}. "
                "Try ASTAP or Astrometry.net, or use Align on Sky."
            )

    @staticmethod
    def _parse_wcs_file(
        wcs_path: str, solution: dict, orig_w: int, orig_h: int, y_origin_bottom: bool
    ) -> Optional[dict]:
        try:
            with open(wcs_path, "rb") as wf:
                hdr = fits.Header.fromstring(wf.read().decode("ascii", errors="ignore"))
        except Exception as exc:
            print(f"Error parsing Skyshot WCS header: {exc}")
            return None
        # The header has NAXIS=0; record the solved frame size so the extractor rescales
        # if Skyshot's frame ever differs from the original image dimensions.
        sol_w = _parse_float(solution.get("width"))
        sol_h = _parse_float(solution.get("height"))
        if sol_w and sol_h:
            hdr["IMAGEW"] = int(sol_w)
            hdr["IMAGEH"] = int(sol_h)
        parsed = FitsWcsExtractor.extract_from_header(
            hdr, orig_w, orig_h, y_origin_bottom=y_origin_bottom, source_label="skyshot_solved"
        )
        if parsed is not None:
            parsed["meta_source"] = "skyshot_solved"
            parsed["is_plate_solved"] = True
        return parsed

    async def solve_file(
        self,
        filepath: str,
        width_px: int = 0,
        height_px: int = 0,
        settings: Optional[dict] = None,
        hints: Optional[dict] = None,
    ) -> dict:
        exe, index = self._require_setup(settings)
        if not os.path.isfile(filepath):
            raise ValueError(f"Image file not found: {filepath}")

        w, h = width_px, height_px
        if w <= 0 or h <= 0:
            _, w, h, _, _ = await asyncio.to_thread(
                _prepare_image_for_solving, filepath, None, os.path.basename(filepath), 256
            )

        ps_cfg = normalize_plate_solver_settings(dict(settings or {}))
        merged_hints = self.build_ConsolidatedHints(
            os.path.basename(filepath), w, h, settings, hints
        )
        return await asyncio.to_thread(
            self._run_skyshot_sync, exe, index, filepath, w, h, merged_hints, ps_cfg["timeout_sec"]
        )

    async def solve_bytes(
        self,
        filename: str,
        raw_bytes: bytes,
        settings: Optional[dict] = None,
        hints: Optional[dict] = None,
    ) -> dict:
        exe, index = self._require_setup(settings)
        ext = os.path.splitext(filename)[1].lower()
        with tempfile.TemporaryDirectory(prefix="skyobs_skyshot_up_") as tmpdir:
            if ext in self.NATIVE_EXTS:
                staged = os.path.join(tmpdir, f"upload{ext}")
                with open(staged, "wb") as f:
                    f.write(raw_bytes)
                _, orig_w, orig_h, _, _ = await asyncio.to_thread(
                    _prepare_image_for_solving, staged, None, filename, 256
                )
            else:
                png_bytes, orig_w, orig_h, _, _ = await asyncio.to_thread(
                    _prepare_image_for_solving, None, raw_bytes, filename, 0, "PNG"
                )
                staged = os.path.join(tmpdir, "upload.png")
                with open(staged, "wb") as f:
                    f.write(png_bytes)

            ps_cfg = normalize_plate_solver_settings(dict(settings or {}))
            merged_hints = self.build_ConsolidatedHints(
                filename, orig_w, orig_h, settings, hints
            )
            return await asyncio.to_thread(
                self._run_skyshot_sync,
                exe,
                index,
                staged,
                orig_w,
                orig_h,
                merged_hints,
                ps_cfg["timeout_sec"],
            )


class AstrometryNetSolver(PlateSolver):
    """Blind online/LAN plate-solver using the nova.astrometry.net (or local ansvr) API."""

    solver_id = "astrometry_net"

    def get_status(self, settings: Optional[dict] = None) -> dict:
        ps_cfg = normalize_plate_solver_settings(dict(settings or {}))
        api_url = ps_cfg["astrometry_api_url"]
        has_key = bool(ps_cfg["astrometry_api_key"])
        is_local_ansvr = "127.0.0.1" in api_url or "localhost" in api_url
        return {
            "available": has_key or is_local_ansvr,
            "has_api_key": has_key,
            "api_url": api_url,
        }

    async def _solve_prepared_jpeg(
        self,
        jpeg_bytes: bytes,
        orig_w: int,
        orig_h: int,
        scaled_w: int,
        scaled_h: int,
        settings: Optional[dict],
        hints: Optional[dict],
    ) -> dict:
        ps_cfg = normalize_plate_solver_settings(dict(settings or {}))
        # The endpoint and API key come ONLY from saved settings. Per-request overrides
        # in hints were removed: they let a caller send the stored key to any host.
        base_url = validate_astrometry_api_url(ps_cfg["astrometry_api_url"])
        api_key = str(ps_cfg["astrometry_api_key"] or "").strip()

        is_local = is_local_solver_url(base_url)
        if not api_key:
            if is_local:
                api_key = "ansvr"
            else:
                raise ValueError(
                    "Astrometry.net API key is not configured. Enter your free API key from "
                    "nova.astrometry.net in My Sky Photos -> Plate Solving Settings."
                )

        timeout_sec = float(ps_cfg["timeout_sec"])
        req_timeout = httpx.Timeout(connect=15.0, read=35.0, write=35.0, pool=15.0)

        # No redirects: a validated host must not be able to bounce the API key elsewhere.
        async with httpx.AsyncClient(timeout=req_timeout, follow_redirects=False) as client:
            # 1. Authenticate session
            login_resp = await client.post(
                f"{base_url}/api/login",
                data={"request-json": json.dumps({"apikey": api_key})},
            )
            if login_resp.status_code >= 400:
                raise ValueError(
                    f"Astrometry.net login failed (HTTP {login_resp.status_code})"
                )
            login_json = login_resp.json()
            if login_json.get("status") != "success" or not login_json.get("session"):
                err_msg = login_json.get("errormessage") or "Invalid API key"
                raise ValueError(f"Astrometry.net authentication error: {err_msg}")
            session_token = str(login_json["session"])

            # 2. Upload downscaled JPEG for blind star-quad solving
            upload_payload: Dict[str, object] = {
                "session": session_token,
                "allow_commercial_use": "n",
                "allow_modifications": "n",
                "publicly_visible": "n",
                "crpix_center": True,
                "downsample_factor": 2 if max(scaled_w, scaled_h) >= 1200 else 1,
            }
            if isinstance(hints, dict) and hints.get("use_coord_hint"):
                ra_h = _parse_float(hints.get("ra"))
                dec_h = _parse_float(hints.get("dec"))
                if ra_h is not None and dec_h is not None:
                    upload_payload["center_ra"] = _wrap_ra_deg(ra_h)
                    upload_payload["center_dec"] = _clamp_dec_deg(dec_h)
                    upload_payload["radius"] = max(
                        2.0, min(180.0, _parse_float(hints.get("radius")) or 35.0)
                    )

            up_resp = await client.post(
                f"{base_url}/api/upload",
                data={"request-json": json.dumps(upload_payload)},
                files={"file": ("sky_photo.jpg", jpeg_bytes, "image/jpeg")},
            )
            if up_resp.status_code >= 400:
                raise ValueError(f"Astrometry.net upload failed (HTTP {up_resp.status_code})")
            up_json = up_resp.json()
            if up_json.get("status") != "success" or up_json.get("subid") is None:
                err_msg = up_json.get("errormessage") or "Upload rejected"
                raise ValueError(f"Astrometry.net upload error: {err_msg}")
            sub_id = int(up_json["subid"])

            # 3. Poll submission -> job_id -> job completion
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout_sec
            job_id: Optional[int] = None

            while loop.time() < deadline:
                await asyncio.sleep(2.0)
                sub_resp = await client.get(f"{base_url}/api/submissions/{sub_id}")
                if sub_resp.status_code >= 400:
                    continue
                sub_data = sub_resp.json()
                jobs = sub_data.get("jobs") or []
                valid_jobs = [int(j) for j in jobs if j is not None]
                if valid_jobs:
                    job_id = valid_jobs[0]
                    break

            if job_id is None:
                raise ValueError(
                    f"Astrometry.net queued submission #{sub_id} did not start within {int(timeout_sec)}s."
                )

            job_status = "solving"
            while loop.time() < deadline:
                job_resp = await client.get(f"{base_url}/api/jobs/{job_id}")
                if job_resp.status_code < 400:
                    jdata = job_resp.json()
                    job_status = str(jdata.get("status") or "").lower()
                    if job_status == "success":
                        break
                    if job_status in ("failure", "error"):
                        raise ValueError(
                            "Astrometry.net could not find a star-pattern match for this image. "
                            "Use Align on Sky to place it visually."
                        )
                await asyncio.sleep(2.5)

            if job_status != "success":
                raise ValueError(
                    f"Astrometry.net job #{job_id} timed out after {int(timeout_sec)}s."
                )

            # 4. Retrieve solved WCS header (or calibration JSON fallback)
            wcs_resp = await client.get(f"{base_url}/wcs_file/{job_id}")
            if wcs_resp.status_code == 200 and len(wcs_resp.content) >= 80:
                parsed = SidecarWcsExtractor.parse_wcs_bytes(
                    wcs_resp.content, orig_w, orig_h
                )
                if parsed is not None:
                    parsed["meta_source"] = "astrometry_solved"
                    parsed["is_plate_solved"] = True
                    return parsed

            cal_resp = await client.get(f"{base_url}/api/jobs/{job_id}/calibration")
            if cal_resp.status_code == 200:
                cal = cal_resp.json()
                ra_c = _parse_float(cal.get("ra"))
                dec_c = _parse_float(cal.get("dec"))
                pixscale = _parse_float(cal.get("pixscale"))  # arcsec/px on uploaded JPEG
                orient = _parse_float(cal.get("orientation")) or 0.0
                parity_val = _parse_float(cal.get("parity")) or 1.0
                if ra_c is not None and dec_c is not None and pixscale and pixscale > 0:
                    deg_per_px_x = (pixscale / 3600.0) * (float(scaled_w) / float(orig_w))
                    deg_per_px_y = (pixscale / 3600.0) * (float(scaled_h) / float(orig_h))
                    fov_w = 2.0 * math.atan(0.5 * orig_w * deg_per_px_x * math.pi / 180.0) * (
                        180.0 / math.pi
                    )
                    fov_h = 2.0 * math.atan(0.5 * orig_h * deg_per_px_y * math.pi / 180.0) * (
                        180.0 / math.pi
                    )
                    return {
                        "ra": round(_wrap_ra_deg(ra_c), 6),
                        "dec": round(_clamp_dec_deg(dec_c), 6),
                        "fov_w": round(fov_w, 5),
                        "fov_h": round(fov_h, 5),
                        "rotation_deg": round(orient % 360.0, 3),
                        "flip_x": bool(parity_val < 0),
                        "meta_source": "astrometry_solved",
                        "is_plate_solved": True,
                    }

            raise ValueError("Astrometry.net solved the job, but calibration WCS could not be parsed.")

    async def solve_file(
        self,
        filepath: str,
        width_px: int = 0,
        height_px: int = 0,
        settings: Optional[dict] = None,
        hints: Optional[dict] = None,
    ) -> dict:
        if not os.path.isfile(filepath):
            raise ValueError(f"Image file not found: {filepath}")
        jpeg_bytes, orig_w, orig_h, sc_w, sc_h = await asyncio.to_thread(
            _prepare_image_for_solving,
            filepath,
            None,
            os.path.basename(filepath),
            1600,
            "JPEG",
        )
        return await self._solve_prepared_jpeg(
            jpeg_bytes, orig_w, orig_h, sc_w, sc_h, settings, hints
        )

    async def solve_bytes(
        self,
        filename: str,
        raw_bytes: bytes,
        settings: Optional[dict] = None,
        hints: Optional[dict] = None,
    ) -> dict:
        jpeg_bytes, orig_w, orig_h, sc_w, sc_h = await asyncio.to_thread(
            _prepare_image_for_solving,
            None,
            raw_bytes,
            filename,
            1600,
            "JPEG",
        )
        return await self._solve_prepared_jpeg(
            jpeg_bytes, orig_w, orig_h, sc_w, sc_h, settings, hints
        )


class PlateSolverRegistry:
    """Registry managing available PlateSolver implementations."""

    def __init__(self):
        self.astap = AstapCliSolver()
        self.skyshot = SkyshotCliSolver()
        self.astrometry = AstrometryNetSolver()
        self._solvers: Dict[str, PlateSolver] = {
            self.astap.solver_id: self.astap,
            self.skyshot.solver_id: self.skyshot,
            self.astrometry.solver_id: self.astrometry,
        }

    def get_solver(self, solver_id: str) -> PlateSolver:
        key = str(solver_id or "").strip().lower()
        solver = self._solvers.get(key)
        if solver is None:
            raise ValueError(
                f"Unknown plate solver '{solver_id}'. Choose 'astap', 'skyshot' or 'astrometry_net'."
            )
        return solver

    def get_all_status(self, settings: Optional[dict] = None) -> dict:
        return {
            "astap": self.astap.get_status(settings),
            "skyshot": self.skyshot.get_status(settings),
            "astrometry_net": self.astrometry.get_status(settings),
        }


plate_solver_registry = PlateSolverRegistry()
