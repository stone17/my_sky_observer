import copy
import ipaddress
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
import yaml

logger = logging.getLogger(__name__)

def env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


# Headless / network-exposed deployment (Docker sets this). Endpoints that launch
# executables or browse the host filesystem are locked down in this mode.
SERVER_MODE = env_flag("MSO_SERVER_MODE")


class ServerModeRestrictionError(PermissionError):
    """A setting that is only changeable in the desktop app was modified in server mode."""


# Repository / install root (the folder holding backend/, frontend/, catalogs/).
# Resolved from this file so behaviour does not depend on the process CWD.
APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IS_FROZEN = bool(getattr(sys, "frozen", False) or hasattr(sys, "_MEIPASS"))
# Third-party tools that build_exe.py bundles into the desktop app (e.g. vendor/skyshot).
BUNDLED_TOOLS_DIR = os.path.join(APP_ROOT, "vendor")


def no_console_window_kwargs() -> dict:
    """subprocess kwargs that stop a console program (ASTAP, Skyshot, PowerShell) from
    flashing up a console window when the windowed desktop app starts it on Windows."""
    if sys.platform == "win32":
        import subprocess

        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def _resolve_dir(env_var: str, default: str) -> str:
    value = os.environ.get(env_var, "").strip()
    return os.path.abspath(os.path.expanduser(value)) if value else os.path.abspath(default)


# All mutable user state lives in ONE directory so it can be backed by a single
# volume (Docker: MSO_DATA_DIR=/app/data) and is never written into the CWD.
USER_DATA_DIR = _resolve_dir(
    "MSO_DATA_DIR", os.path.join(os.path.expanduser("~"), ".my_sky_observer")
)
# Image cache: overridable; packaged builds keep it in the user data dir, a source
# checkout keeps it next to the code (where it has always been).
CACHE_DIR = _resolve_dir(
    "MSO_CACHE_DIR",
    os.path.join(USER_DATA_DIR, "image_cache") if IS_FROZEN else os.path.join(APP_ROOT, "image_cache"),
)
SETTINGS_USER_FILE = os.path.join(USER_DATA_DIR, "settings_user.yaml")
SETTINGS_DEFAULT_FILE = "settings_default.yaml"
# When MSO_DATA_DIR is set explicitly (Docker, tests) the caller owns the location, so
# legacy files next to the code are ignored instead of being migrated in.
_EXPLICIT_DATA_DIR = bool(os.environ.get("MSO_DATA_DIR", "").strip())
SETTINGS_JSON_LEGACY = os.path.join(
    USER_DATA_DIR if _EXPLICIT_DATA_DIR else APP_ROOT, "settings.json"
)
COMPONENTS_FILE = "components.yaml"
FAVORITES_USER_FILE = os.path.join(USER_DATA_DIR, "favorites.yaml")
EPHEMERIDES_USER_FILE = os.path.join(USER_DATA_DIR, "ephemerides.json")

# Settings files are read and written from both FastAPI threadpool workers and the
# event loop; one re-entrant lock serialises cache + file access.
_settings_lock = threading.RLock()


def _legacy_settings_candidates() -> list:
    """Pre-MSO_DATA_DIR locations of settings_user.yaml (CWD and install root)."""
    seen, out = set(), []
    for base in (os.getcwd(), APP_ROOT):
        path = os.path.abspath(os.path.join(base, "settings_user.yaml"))
        if path not in seen and path != os.path.abspath(SETTINGS_USER_FILE):
            seen.add(path)
            out.append(path)
    return out


def migrate_legacy_settings_file() -> None:
    """Copy a legacy CWD-relative settings_user.yaml into USER_DATA_DIR once."""
    if _EXPLICIT_DATA_DIR or os.path.exists(SETTINGS_USER_FILE):
        return
    for legacy in _legacy_settings_candidates():
        if os.path.isfile(legacy):
            try:
                os.makedirs(USER_DATA_DIR, exist_ok=True)
                shutil.copy2(os.path.realpath(legacy), SETTINGS_USER_FILE)
                logger.info("Migrated settings from %s to %s", legacy, SETTINGS_USER_FILE)
            except OSError as exc:
                logger.error("Could not migrate legacy settings %s: %s", legacy, exc)
            return


def atomic_write_text(path: str, text: str) -> None:
    """Write text atomically. Symlinks are resolved so the link target is replaced,
    not the link itself."""
    target = os.path.realpath(path)
    parent_dir = os.path.dirname(target)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    tmp_file = f"{target}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        try:
            f = open(tmp_file, "w", encoding="utf-8")
        except PermissionError:
            # The directory is not writable (e.g. a root-owned Docker volume) but the file
            # itself may be; a non-atomic write beats losing the save entirely.
            if not (os.path.isfile(target) and os.access(target, os.W_OK)):
                raise
            logger.warning(
                "Directory %s is not writable; writing %s in place (non-atomic). "
                "Fix the directory's ownership to restore atomic saves.",
                parent_dir, target,
            )
            with open(target, "w", encoding="utf-8") as direct:
                direct.write(text)
                direct.flush()
                os.fsync(direct.fileno())
            return
        with f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_file, target)
    finally:
        if os.path.exists(tmp_file):
            try:
                os.remove(tmp_file)
            except OSError:
                pass

_HOSTNAME_RE = re.compile(
    r"^[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?"
    r"(\.[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?)*$"
)


def validate_nina_host(host: str) -> str:
    """Validate that nina_host is a safe hostname or IP address without URL injection characters."""
    if host is None:
        return "localhost"
    cleaned = str(host).strip()
    if not cleaned:
        return "localhost"

    # Reject any URL schemes, paths, query strings, credentials, or ports
    if any(ch in cleaned for ch in ("/", "\\", "?", "#", "@", " ", "\t", "\r", "\n")):
        raise ValueError(f"Invalid N.I.N.A. host: {host!r}")

    # Check if valid IPv4 or IPv6 address (strip brackets if IPv6 literal)
    ip_candidate = (
        cleaned[1:-1]
        if cleaned.startswith("[") and cleaned.endswith("]")
        else cleaned
    )
    try:
        ip_obj = ipaddress.ip_address(ip_candidate)
        if isinstance(ip_obj, ipaddress.IPv6Address):
            return f"[{ip_obj.compressed}]"
        return str(ip_obj)
    except ValueError:
        pass

    # Disallow colons (ports) in hostnames
    if ":" in cleaned or len(cleaned) > 253 or not _HOSTNAME_RE.match(cleaned):
        raise ValueError(f"Invalid N.I.N.A. hostname or IP address: {host!r}")

    return cleaned

_settings_cache = {
    "user_file": None,
    "user_mtime": None,
    "legacy_mtime": None,
    "favorites_file": None,
    "favorites_mtime": None,
    "data": None,
}


_default_settings_cache: dict = {}


def default_section(name: str) -> dict:
    """A copy of one section of settings_default.yaml (telescope, camera, location).

    The single source for fallback equipment/location values, so code paths that
    lack a user setting never drift from the shipped defaults.
    """
    if "data" not in _default_settings_cache:
        data = {}
        path = get_resource_path(SETTINGS_DEFAULT_FILE)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
        except Exception as exc:
            logger.error("Failed to read default settings %s: %s", path, exc)
        _default_settings_cache["data"] = data
    section = _default_settings_cache["data"].get(name)
    return copy.deepcopy(section) if isinstance(section, dict) else {}


def get_resource_path(relative_path: str) -> str:
    if hasattr(sys, "_MEIPASS"):
        return os.path.join(sys._MEIPASS, relative_path)
    return os.path.join(APP_ROOT, relative_path)


def _get_file_mtime(path: str):
    try:
        return os.path.getmtime(path) if os.path.exists(path) else None
    except OSError:
        return None


def invalidate_settings_cache():
    with _settings_lock:
        _invalidate_settings_cache_locked()


def _invalidate_settings_cache_locked():
    _settings_cache["user_file"] = None
    _settings_cache["user_mtime"] = None
    _settings_cache["legacy_mtime"] = None
    _settings_cache["favorites_file"] = None
    _settings_cache["favorites_mtime"] = None
    _settings_cache["data"] = None


def _normalize_favorites_list(raw_favorites) -> list:
    if not isinstance(raw_favorites, list):
        return []
    seen = set()
    normalized = []
    for item in raw_favorites:
        name = str(item).strip() if item is not None else ""
        if name and name not in seen:
            seen.add(name)
            normalized.append(name)
    return normalized


def load_favorites(favorites_file: str = None) -> dict:
    if favorites_file is None:
        favorites_file = FAVORITES_USER_FILE
    result = {"favorites": [], "filter_favorites_only": False}
    if os.path.exists(favorites_file):
        try:
            with open(favorites_file, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
            if isinstance(data, list):
                result["favorites"] = _normalize_favorites_list(data)
            elif isinstance(data, dict):
                result["favorites"] = _normalize_favorites_list(data.get("favorites", []))
                if "filter_favorites_only" in data:
                    result["filter_favorites_only"] = bool(data["filter_favorites_only"])
        except Exception as exc:
            logger.error("Failed to read favorites file %s: %s", favorites_file, exc)
    return result


def save_favorites(
    favorites: list,
    filter_favorites_only: bool = None,
    favorites_file: str = None,
) -> dict:
    if favorites_file is None:
        favorites_file = FAVORITES_USER_FILE
    existing = load_favorites(favorites_file=favorites_file)
    norm_favs = _normalize_favorites_list(favorites)
    eff_filter = (
        bool(filter_favorites_only)
        if filter_favorites_only is not None
        else existing.get("filter_favorites_only", False)
    )
    payload = {
        "favorites": norm_favs,
        "filter_favorites_only": eff_filter,
    }
    with _settings_lock:
        atomic_write_text(favorites_file, yaml.dump(payload, default_flow_style=False))

        if _settings_cache["data"] is not None:
            cs = _settings_cache["data"].setdefault("client_settings", {})
            cs["favorites"] = list(norm_favs)
            cs["filter_favorites_only"] = eff_filter
            _settings_cache["favorites_file"] = favorites_file
            _settings_cache["favorites_mtime"] = _get_file_mtime(favorites_file)

    return payload


def load_ephemerides() -> list:
    if os.path.exists(EPHEMERIDES_USER_FILE):
        try:
            with open(EPHEMERIDES_USER_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return data
        except Exception as exc:
            logger.error("Failed to read ephemerides file %s: %s", EPHEMERIDES_USER_FILE, exc)
    return []


def save_ephemerides(ephemerides: list) -> list:
    with _settings_lock:
        atomic_write_text(EPHEMERIDES_USER_FILE, json.dumps(ephemerides, indent=2))
    return ephemerides


_NON_PROFILE_KEYS = (
    "catalogs",
    "min_altitude",
    "sort_key",
    "client_settings",
    "location",
    "nina_host",
    "user_images_folder",
    "plate_solver",
    "active_profile",
    "profiles",
    "image_server",
    "image_resolution",
    "image_source",
    "image_timeout",
)


def _normalize_image_server_settings(
    settings: dict, explicit_source: dict = None
) -> None:
    if not isinstance(settings.get("image_server"), dict):
        settings["image_server"] = {
            "resolution": 1024,
            "timeout": 120,
            "source": "dss2r",
        }

    img_srv = settings["image_server"]
    src_has_nested_res = (
        isinstance(explicit_source, dict)
        and isinstance(explicit_source.get("image_server"), dict)
        and "resolution" in explicit_source["image_server"]
    )
    src_has_nested_source = (
        isinstance(explicit_source, dict)
        and isinstance(explicit_source.get("image_server"), dict)
        and "source" in explicit_source["image_server"]
    )
    src_has_nested_timeout = (
        isinstance(explicit_source, dict)
        and isinstance(explicit_source.get("image_server"), dict)
        and "timeout" in explicit_source["image_server"]
    )

    if "image_resolution" in settings:
        flat_res = settings.pop("image_resolution")
        if flat_res is not None and (
            "resolution" not in img_srv
            or (
                isinstance(explicit_source, dict)
                and "image_resolution" in explicit_source
                and not src_has_nested_res
            )
        ):
            img_srv["resolution"] = flat_res
    if "image_source" in settings:
        flat_src = settings.pop("image_source")
        if flat_src is not None and (
            "source" not in img_srv
            or (
                isinstance(explicit_source, dict)
                and "image_source" in explicit_source
                and not src_has_nested_source
            )
        ):
            img_srv["source"] = flat_src
    if "image_timeout" in settings:
        flat_to = settings.pop("image_timeout")
        if flat_to is not None and (
            "timeout" not in img_srv
            or (
                isinstance(explicit_source, dict)
                and "image_timeout" in explicit_source
                and not src_has_nested_timeout
            )
        ):
            img_srv["timeout"] = flat_to

    try:
        img_srv["resolution"] = int(img_srv.get("resolution", 1024))
    except (TypeError, ValueError):
        img_srv["resolution"] = 1024
    try:
        img_srv["timeout"] = int(img_srv.get("timeout", 120))
    except (TypeError, ValueError):
        img_srv["timeout"] = 120
    img_srv["source"] = str(img_srv.get("source") or "dss2r")


def _sanitize_profiles_dict(settings: dict) -> None:
    if "profiles" in settings and isinstance(settings["profiles"], dict):
        for p in settings["profiles"].values():
            if isinstance(p, dict):
                for non_prof_key in _NON_PROFILE_KEYS:
                    p.pop(non_prof_key, None)


def _quarantine_corrupt_file(path: str, exc: Exception) -> None:
    """Move an unreadable settings file aside so a later save cannot overwrite the
    user's only copy with factory defaults."""
    backup = f"{path}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}"
    try:
        shutil.copy2(os.path.realpath(path), backup)
        logger.error(
            "Could not parse %s (%s). Falling back to defaults; the unreadable file "
            "was preserved as %s.", path, exc, backup,
        )
    except OSError as copy_exc:
        logger.error("Could not parse %s (%s) and backing it up failed: %s", path, exc, copy_exc)


def load_settings(
    user_file: str = SETTINGS_USER_FILE,
    default_file: str = SETTINGS_DEFAULT_FILE,
    legacy_file: str = SETTINGS_JSON_LEGACY,
    favorites_file: str = None,
) -> dict:
    with _settings_lock:
        return _load_settings_locked(user_file, default_file, legacy_file, favorites_file)


def _load_settings_locked(user_file, default_file, legacy_file, favorites_file) -> dict:
    if user_file == SETTINGS_USER_FILE:
        migrate_legacy_settings_file()
    if favorites_file is None:
        favorites_file = FAVORITES_USER_FILE
    current_mtime = _get_file_mtime(user_file)
    legacy_mtime = _get_file_mtime(legacy_file)
    fav_mtime = _get_file_mtime(favorites_file)
    if (
        _settings_cache["data"] is not None
        and _settings_cache["user_file"] == user_file
        and _settings_cache["user_mtime"] == current_mtime
        and _settings_cache["legacy_mtime"] == legacy_mtime
        and _settings_cache["favorites_file"] == favorites_file
        and _settings_cache["favorites_mtime"] == fav_mtime
    ):
        return copy.deepcopy(_settings_cache["data"])

    settings = {}
    default_path = get_resource_path(default_file)
    if os.path.exists(default_path):
        try:
            with open(default_path, "r", encoding="utf-8") as f:
                settings = yaml.safe_load(f) or {}
        except Exception as exc:
            logger.error("Failed to read default settings %s: %s", default_path, exc)

    migrated_from_legacy = False
    user_override_source = None
    if os.path.exists(user_file):
        user = None
        try:
            with open(user_file, "r", encoding="utf-8") as f:
                user = yaml.safe_load(f) or {}
            if not isinstance(user, dict):
                raise ValueError(f"top-level YAML must be a mapping, got {type(user).__name__}")
        except Exception as exc:
            user = None
            _quarantine_corrupt_file(user_file, exc)
        if user is not None:
            user_override_source = user
            for k, v in user.items():
                if k == "profiles" and isinstance(v, dict):
                    settings["profiles"] = v
                elif (
                    isinstance(v, dict)
                    and k in settings
                    and isinstance(settings[k], dict)
                ):
                    settings[k].update(v)
                else:
                    settings[k] = v
    elif os.path.exists(legacy_file):
        try:
            with open(legacy_file, "r") as f:
                legacy = json.load(f) or {}
                user_override_source = legacy
                for k, v in legacy.items():
                    if k == "profiles" and isinstance(v, dict):
                        settings["profiles"] = v
                    elif (
                        isinstance(v, dict)
                        and k in settings
                        and isinstance(settings[k], dict)
                    ):
                        settings[k].update(v)
                    else:
                        settings[k] = v
                migrated_from_legacy = True
        except Exception as exc:
            logger.error("Failed to read legacy settings %s: %s", legacy_file, exc)

    if "profiles" not in settings or settings["profiles"] is None:
        settings["profiles"] = {}
    if "client_settings" not in settings or settings["client_settings"] is None:
        settings["client_settings"] = {}

    _normalize_image_server_settings(settings, explicit_source=user_override_source)

    for legacy_key in ("filter_active_alt", "filter_na_alt", "min_hours"):
        if legacy_key in settings:
            settings["client_settings"][legacy_key] = settings.pop(legacy_key)

    _sanitize_profiles_dict(settings)

    # Sync favorites from dedicated user-folder file (or migrate from settings if file doesn't exist yet)
    cs = settings["client_settings"]
    if os.path.exists(favorites_file):
        fav_data = load_favorites(favorites_file=favorites_file)
        cs["favorites"] = fav_data["favorites"]
        cs["filter_favorites_only"] = fav_data["filter_favorites_only"]
    else:
        existing_favs = _normalize_favorites_list(cs.get("favorites", []))
        existing_filter = bool(cs.get("filter_favorites_only", False))
        cs["favorites"] = existing_favs
        cs["filter_favorites_only"] = existing_filter
        if existing_favs or existing_filter:
            try:
                save_favorites(
                    existing_favs,
                    filter_favorites_only=existing_filter,
                    favorites_file=favorites_file,
                )
            except Exception as exc:
                logger.error("Failed to migrate favorites to %s: %s", favorites_file, exc)

    if migrated_from_legacy:
        save_settings(settings, user_file=user_file, favorites_file=favorites_file)
        current_mtime = _get_file_mtime(user_file)

    fav_mtime = _get_file_mtime(favorites_file)
    _settings_cache["user_file"] = user_file
    _settings_cache["user_mtime"] = current_mtime
    _settings_cache["legacy_mtime"] = legacy_mtime
    _settings_cache["favorites_file"] = favorites_file
    _settings_cache["favorites_mtime"] = fav_mtime
    _settings_cache["data"] = copy.deepcopy(settings)
    return settings


def save_settings(
    settings: dict,
    user_file: str = SETTINGS_USER_FILE,
    favorites_file: str = None,
):
    with _settings_lock:
        _save_settings_locked(settings, user_file, favorites_file)


def _save_settings_locked(settings: dict, user_file: str, favorites_file: str):
    if favorites_file is None:
        favorites_file = FAVORITES_USER_FILE

    cs = settings.get("client_settings")
    if isinstance(cs, dict) and ("favorites" in cs or "filter_favorites_only" in cs):
        favs = _normalize_favorites_list(cs.get("favorites", []))
        filt = cs.get("filter_favorites_only")
        cs["favorites"] = favs
        if filt is not None:
            cs["filter_favorites_only"] = bool(filt)
        try:
            save_favorites(
                favs,
                filter_favorites_only=cs.get("filter_favorites_only"),
                favorites_file=favorites_file,
            )
        except Exception as exc:
            logger.error("Failed to save favorites to %s: %s", favorites_file, exc)
    elif os.path.exists(favorites_file):
        fav_data = load_favorites(favorites_file=favorites_file)
        settings.setdefault("client_settings", {})["favorites"] = fav_data["favorites"]
        settings["client_settings"]["filter_favorites_only"] = fav_data[
            "filter_favorites_only"
        ]

    _normalize_image_server_settings(settings)
    _sanitize_profiles_dict(settings)

    atomic_write_text(user_file, yaml.dump(settings, default_flow_style=False))
    _settings_cache["user_file"] = user_file
    _settings_cache["user_mtime"] = _get_file_mtime(user_file)
    _settings_cache["legacy_mtime"] = _get_file_mtime(SETTINGS_JSON_LEGACY)
    _settings_cache["favorites_file"] = favorites_file
    _settings_cache["favorites_mtime"] = _get_file_mtime(favorites_file)
    _settings_cache["data"] = copy.deepcopy(settings)


# Plate-solver fields owned by /api/user-images/solver-settings. The generic settings
# endpoint must neither leak nor overwrite them.
_SOLVER_SECRET_KEYS = ("astrometry_api_key",)


def redact_settings_secrets(settings: dict) -> dict:
    """Return a copy safe to send to the browser (no API keys)."""
    out = copy.deepcopy(settings)
    ps = out.get("plate_solver")
    if isinstance(ps, dict):
        ps["has_astrometry_api_key"] = bool(ps.get("astrometry_api_key"))
        for key in _SOLVER_SECRET_KEYS:
            ps.pop(key, None)
    return out


def get_user_images_folder(settings: dict) -> str:
    """The photo folder to scan: the saved setting, else MSO_USER_IMAGES_DIR. The env var
    is how an operator points a server (e.g. Docker, where server mode blocks changing
    the folder through the API) at a mounted photo directory."""
    folder = str((settings or {}).get("user_images_folder") or "").strip()
    return folder or os.environ.get("MSO_USER_IMAGES_DIR", "").strip()


def enforce_server_mode_restrictions(current_settings: dict, data: dict) -> None:
    """In server mode, refuse changes to settings that run executables or point the
    server at arbitrary host folders."""
    if not SERVER_MODE or not isinstance(data, dict):
        return
    if "user_images_folder" in data and str(data.get("user_images_folder") or "").strip() != str(
        current_settings.get("user_images_folder") or ""
    ).strip():
        raise ServerModeRestrictionError(
            "Changing the user images folder is disabled in server mode (MSO_SERVER_MODE)."
        )
    new_ps = data.get("plate_solver")
    if isinstance(new_ps, dict):
        cur_ps = current_settings.get("plate_solver") or {}
        for key, label in (
            ("astap_path", "ASTAP executable path"),
            ("skyshot_path", "Skyshot executable path"),
            ("skyshot_index_path", "Skyshot index folder"),
        ):
            if key in new_ps and str(new_ps.get(key) or "").strip() != str(
                cur_ps.get(key) or ""
            ).strip():
                raise ServerModeRestrictionError(
                    f"Changing the {label} is disabled in server mode (MSO_SERVER_MODE)."
                )


def merge_settings_update(current_settings: dict, data: dict) -> dict:
    if isinstance(data.get("plate_solver"), dict):
        # Never accept secrets (or the redaction marker) through the generic path.
        data = dict(data)
        data["plate_solver"] = {
            k: v
            for k, v in data["plate_solver"].items()
            if k not in _SOLVER_SECRET_KEYS and k != "has_astrometry_api_key"
        }
    enforce_server_mode_restrictions(current_settings, data)
    if "catalogs" in data and isinstance(data["catalogs"], str):
        data["catalogs"] = [c.strip() for c in data["catalogs"].split(",") if c.strip()]

    if "nina_host" in data and data["nina_host"]:
        data["nina_host"] = validate_nina_host(data["nina_host"])

    for k, v in data.items():
        if k == "profiles" and isinstance(v, dict):
            current_settings["profiles"] = v
        elif (
            isinstance(v, dict)
            and k in current_settings
            and isinstance(current_settings[k], dict)
        ):
            current_settings[k].update(v)
        else:
            current_settings[k] = v

    for legacy_key in ("filter_active_alt", "filter_na_alt", "min_hours"):
        if legacy_key in current_settings:
            current_settings.setdefault("client_settings", {})[legacy_key] = (
                current_settings.pop(legacy_key)
            )

    _normalize_image_server_settings(current_settings, explicit_source=data)
    _sanitize_profiles_dict(current_settings)

    return current_settings


def load_presets(components_file: str = COMPONENTS_FILE) -> dict:
    comp_path = get_resource_path(components_file)
    if os.path.exists(comp_path):
        try:
            with open(comp_path, "r", encoding="utf-8") as f:
                return yaml.safe_load(f) or {}
        except Exception as exc:
            logger.error("Failed to read components file %s: %s", comp_path, exc)
    return {}
