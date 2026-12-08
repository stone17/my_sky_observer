import asyncio
import json
import os
import sys
from typing import Optional

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .astro_utils import AstroCalculator, auto_stretch_image
from .config import (
    CACHE_DIR,
    COMPONENTS_FILE,
    FAVORITES_USER_FILE,
    SETTINGS_DEFAULT_FILE,
    SETTINGS_JSON_LEGACY,
    SERVER_MODE,
    SETTINGS_USER_FILE,
    USER_DATA_DIR,
    ServerModeRestrictionError,
    enforce_server_mode_restrictions,
    default_section,
    get_user_images_folder,
    get_resource_path,
    invalidate_settings_cache,
    load_ephemerides,
    load_favorites,
    load_presets,
    load_settings,
    merge_settings_update,
    redact_settings_secrets,
    save_ephemerides,
    save_favorites,
    save_settings,
    validate_nina_host,
)
from .coords import CoordinateParseError, parse_ra_dec
from .data_manager import CatalogManager
from .image_service import (
    download_image,
    get_cache_info,
    get_cache_status_info,
    get_custom_coord_hash,
    get_setup_hash,
    list_cached_sky_images,
    purge_image_cache,
    resolve_safe_cache_path,
    save_custom_image_meta,
)
from .sky_atlas import (
    resolve_active_atlas_dir,
    resolve_safe_dir_file,
)
from .user_images_service import (
    open_native_folder_dialog,
    user_image_manager,
)
from .astap_download import astap_downloader
from .skyshot_index_download import skyshot_index_downloader
from .plate_solver import (
    normalize_plate_solver_settings,
    plate_solver_registry,
    validate_astrometry_api_url,
)
from .models import (
    Camera,
    FetchImageRequest,
    FOVRectangle,
    Location,
    NinaFramingRequest,
    Telescope,
)
from .stream_service import (
    StreamSession,
    apply_stream_query_overrides,
    background_download_manager,
    build_single_object_details,
    calculator,
    catalogs,
    compute_fov_and_setup,
    get_sorted_objects,
)

# Legacy alias for older test scripts
SETTINGS_FILE = SETTINGS_JSON_LEGACY

app = FastAPI()


@app.exception_handler(ServerModeRestrictionError)
async def _server_mode_restriction_handler(request: Request, exc: ServerModeRestrictionError):
    return JSONResponse(status_code=403, content={"detail": str(exc)})


_default_cors_origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
]
_env_cors = os.environ.get("CORS_ORIGINS", "")
cors_origins = (
    [o.strip() for o in _env_cors.split(",") if o.strip()]
    if _env_cors.strip()
    else _default_cors_origins
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


@app.middleware("http")
async def disable_html_cache(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.endswith(".html"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


APP_SIGNATURE = "my-sky-observer"


@app.get("/api/health")
def health():
    """Lightweight liveness probe. run.py also uses the signature + instance token to
    make sure it is talking to *this* process and not some other service on the port."""
    return {
        "app": APP_SIGNATURE,
        "instance": os.environ.get("MSO_INSTANCE_TOKEN", ""),
    }


# --- Settings & Profiles Endpoints ---
@app.get("/api/settings")
def get_settings():
    settings = redact_settings_secrets(load_settings())
    if "profiles" in settings:
        for p in settings["profiles"].values():
            if "catalogs" in p:
                del p["catalogs"]
    settings["server_mode"] = SERVER_MODE
    return JSONResponse(content=settings)


@app.post("/api/settings")
async def set_settings(request: Request):
    data = await request.json()
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Settings payload must be an object")
    data.pop("server_mode", None)  # read-only flag echoed back by the frontend
    current_settings = load_settings()
    try:
        new_ps = data.get("plate_solver")
        if isinstance(new_ps, dict) and new_ps.get("astrometry_api_url"):
            new_ps["astrometry_api_url"] = validate_astrometry_api_url(
                str(new_ps["astrometry_api_url"])
            )
        updated_settings = merge_settings_update(current_settings, data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    save_settings(updated_settings)
    return {"status": "ok"}


@app.get("/api/favorites")
def get_favorites_endpoint():
    settings = load_settings()
    cs = settings.get("client_settings", {})
    fav_data = load_favorites()
    if not os.path.exists(FAVORITES_USER_FILE) and cs.get("favorites"):
        fav_data["favorites"] = cs.get("favorites", [])
        fav_data["filter_favorites_only"] = bool(cs.get("filter_favorites_only", False))
    return JSONResponse(content=fav_data)


@app.post("/api/favorites")
async def set_favorites_endpoint(request: Request):
    data = await request.json()
    if isinstance(data, list):
        favs = data
        filt = None
    elif isinstance(data, dict):
        favs = data.get("favorites", [])
        filt = data.get("filter_favorites_only")
    else:
        raise HTTPException(status_code=400, detail="Invalid favorites payload")

    saved_favs = save_favorites(favs, filter_favorites_only=filt)
    current_settings = load_settings()
    cs = current_settings.setdefault("client_settings", {})
    cs["favorites"] = saved_favs["favorites"]
    cs["filter_favorites_only"] = saved_favs["filter_favorites_only"]
    save_settings(current_settings)
    return JSONResponse(content={"status": "ok", **saved_favs})


@app.get("/api/profiles")
def get_profiles():
    settings = load_settings()
    profiles = settings.get("profiles", {})
    for p in profiles.values():
        if "catalogs" in p:
            del p["catalogs"]
    return profiles


@app.post("/api/profiles/{name:path}")
async def save_profile(name: str, request: Request):
    data = await request.json()
    if "catalogs" in data:
        del data["catalogs"]
    settings = load_settings()
    settings.setdefault("profiles", {})[name] = data
    save_settings(settings)
    return {"status": "saved"}


@app.delete("/api/profiles/{name:path}")
def delete_profile(name: str):
    settings = load_settings()
    if "profiles" in settings and name in settings["profiles"]:
        del settings["profiles"][name]
        save_settings(settings)
        return {"status": "deleted"}
    return JSONResponse(content={"error": "Not found"}, status_code=404)


@app.get("/api/presets")
def get_presets():
    return load_presets()


@app.get("/api/catalogs")
def get_catalogs():
    return CatalogManager.get_available_catalogs()


# --- Geocoding Endpoint ---
@app.get("/api/geocode")
async def geocode_city(city: str):
    if not city or len(city) < 2:
        return JSONResponse(
            content={"error": "City name is too short"}, status_code=400
        )
    url = "https://geocoding-api.open-meteo.com/v1/search"
    params = {"name": city, "count": 10, "language": "en", "format": "json"}
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(url, params=params, timeout=10)
            resp.raise_for_status()
            data = resp.json()
        if "results" not in data:
            return JSONResponse(content=[], status_code=200)
        results = [
            {
                "name": r.get("name"),
                "country": r.get("country"),
                "admin1": r.get("admin1", ""),
                "latitude": round(r.get("latitude"), 4),
                "longitude": round(r.get("longitude"), 4),
            }
            for r in data["results"]
        ]
        return JSONResponse(content=results)
    except Exception as e:
        return JSONResponse(content={"error": str(e)}, status_code=500)


# --- Solar System & Ephemeris Endpoints ---
@app.get("/api/solar-system-positions")
def get_solar_system_positions_endpoint(
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    elevation: Optional[float] = 0.0,
    time_str: Optional[str] = None,
):
    settings = load_settings()
    loc = settings.get("location", {})
    eff_lat = lat if lat is not None else float(loc.get("latitude", 51.5))
    eff_lon = lon if lon is not None else float(loc.get("longitude", -0.1))
    eff_elev = (
        elevation if elevation is not None else float(loc.get("elevation", 0.0))
    )

    positions = calculator.get_solar_system_positions(
        lat=eff_lat, lon=eff_lon, elevation=eff_elev, time_str=time_str
    )
    return JSONResponse(content=positions)


@app.get("/api/ephemeris/search")
async def search_ephemeris_objects(q: str):
    matches = await calculator.search_horizons_objects(q)
    return JSONResponse(content=matches)


@app.post("/api/ephemeris/download")
async def download_ephemeris_endpoint(request: Request):
    data = await request.json()
    object_name = str(data.get("object_name", "")).strip()
    command = str(data.get("command", "")).strip()
    start_time = str(data.get("start_time", "")).strip()
    stop_time = str(data.get("stop_time", "")).strip()
    step_hours = int(data.get("step_hours", 12))
    color = str(data.get("color", "#10B981")).strip() or "#10B981"

    if not command and not object_name:
        raise HTTPException(
            status_code=400, detail="Object name or JPL command is required"
        )

    settings = load_settings()
    loc = settings.get("location", {})
    lat = float(data.get("lat", loc.get("latitude", 51.5)))
    lon = float(data.get("lon", loc.get("longitude", -0.1)))
    elevation = float(data.get("elevation", loc.get("elevation", 0.0)))

    try:
        ephem_data = await calculator.fetch_horizons_ephemeris(
            command=command,
            object_name=object_name,
            start_time_str=start_time,
            stop_time_str=stop_time,
            step_hours=step_hours,
            lat=lat,
            lon=lon,
            elevation=elevation,
            color=color,
        )

        ephems = load_ephemerides()
        ephems = [
            e
            for e in ephems
            if e.get("id") != ephem_data["id"]
            and e.get("command") != ephem_data["command"]
        ]
        ephems.append(ephem_data)
        save_ephemerides(ephems)

        return JSONResponse(content=ephem_data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Failed to download ephemeris: {exc}"
        ) from exc


@app.get("/api/ephemeris/list")
def list_ephemerides_endpoint():
    ephems = load_ephemerides()
    return JSONResponse(content=ephems)


@app.patch("/api/ephemeris/{ephem_id}")
async def update_ephemeris_endpoint(ephem_id: str, request: Request):
    patch = await request.json()
    ephems = load_ephemerides()
    target = None
    for item in ephems:
        if item.get("id") == ephem_id:
            if "visible" in patch:
                item["visible"] = bool(patch["visible"])
            if "color" in patch and isinstance(patch["color"], str) and patch["color"].strip():
                item["color"] = patch["color"].strip()
            if "name" in patch and isinstance(patch["name"], str) and patch["name"].strip():
                item["name"] = patch["name"].strip()
            target = item
            break
    if target is None:
        raise HTTPException(status_code=404, detail="Ephemeris not found")
    save_ephemerides(ephems)
    return JSONResponse(content=target)


@app.delete("/api/ephemeris/{ephem_id}")
def delete_ephemeris_endpoint(ephem_id: str):
    ephems = load_ephemerides()
    updated = [e for e in ephems if e.get("id") != ephem_id]
    save_ephemerides(updated)
    return JSONResponse(content={"status": "ok", "remaining": len(updated)})


# --- Streaming & Object Details Endpoints ---
@app.get("/api/stream-objects")
async def stream_objects_endpoint(
    request: Request,
    focal_length: float,
    sensor_width: float,
    sensor_height: float,
    latitude: float,
    longitude: float,
    sort_key: str = "time",
    catalogs: str = "",
):
    settings = apply_stream_query_overrides(
        load_settings(),
        request,
        focal_length,
        sensor_width,
        sensor_height,
        latitude,
        longitude,
        catalogs,
        sort_key,
    )
    session = StreamSession(request, settings)
    return StreamingResponse(session.generate_stream(), media_type="text/event-stream")


@app.post("/api/downloads/start")
async def start_background_downloads(request: Request):
    base = load_settings()
    body = {}
    try:
        raw_body = await request.body()
        if raw_body:
            parsed = await request.json()
            if isinstance(parsed, dict):
                body = parsed
    except Exception:
        body = {}

    qp = request.query_params
    focal_length = float(
        qp.get(
            "focal_length",
            body.get("focal_length", base.get("telescope", {}).get("focal_length", default_section("telescope").get("focal_length"))),
        )
    )
    sensor_width = float(
        qp.get(
            "sensor_width",
            body.get("sensor_width", base.get("camera", {}).get("sensor_width", default_section("camera").get("sensor_width"))),
        )
    )
    sensor_height = float(
        qp.get(
            "sensor_height",
            body.get("sensor_height", base.get("camera", {}).get("sensor_height", default_section("camera").get("sensor_height"))),
        )
    )
    latitude = float(
        qp.get(
            "latitude",
            body.get("latitude", base.get("location", {}).get("latitude", default_section("location").get("latitude"))),
        )
    )
    longitude = float(
        qp.get(
            "longitude",
            body.get("longitude", base.get("location", {}).get("longitude", default_section("location").get("longitude"))),
        )
    )
    sort_key = str(
        qp.get(
            "sort_key",
            body.get("sort_key", base.get("client_settings", {}).get("sort_key", "time")),
        )
    )
    catalogs_val = qp.get("catalogs", body.get("catalogs", ""))
    if isinstance(catalogs_val, list):
        catalogs_str = ",".join(str(c) for c in catalogs_val)
    else:
        catalogs_str = str(catalogs_val or "")

    settings = apply_stream_query_overrides(
        base,
        request,
        focal_length,
        sensor_width,
        sensor_height,
        latitude,
        longitude,
        catalogs_str,
        sort_key,
    )
    if "download_mode" in body:
        settings["download_mode"] = str(body["download_mode"])
    elif "mode" in body:
        settings["download_mode"] = str(body["mode"])
    if isinstance(body.get("target_names"), list):
        settings["target_names"] = [str(n) for n in body["target_names"][:50000]]
    if "obs_date" in body and body.get("obs_date") and "obs_date" not in qp:
        settings["obs_date"] = str(body["obs_date"]).strip()

    status = await background_download_manager.start_from_settings(settings)
    return JSONResponse(content={"status": "started", **status})


@app.get("/api/downloads/status")
def get_background_downloads_status():
    return JSONResponse(content=background_download_manager.get_status())


@app.post("/api/downloads/stop")
async def stop_background_downloads():
    status = await background_download_manager.stop()
    return JSONResponse(content={"status": "stopped", **status})


@app.get("/api/object-details/{obj_id:path}")
async def get_object_details(
    obj_id: str,
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
    tz_offset: Optional[float] = None,
    min_hours_altitude: Optional[float] = None,
    obs_date: Optional[str] = None,
):
    settings = load_settings()
    settings.pop("catalogs", None)
    if latitude is not None and longitude is not None:
        settings["location"] = {"latitude": latitude, "longitude": longitude}
    if tz_offset is not None:
        settings["tz_offset"] = tz_offset
        settings.setdefault("client_settings", {})["tz_offset"] = tz_offset
    if min_hours_altitude is not None:
        settings["min_hours_altitude"] = min_hours_altitude
        settings.setdefault("client_settings", {})["min_hours_altitude"] = (
            min_hours_altitude
        )
    if obs_date and obs_date.strip():
        settings["obs_date"] = obs_date.strip()
    return await build_single_object_details(
        obj_id, settings, catalog_manager=catalogs
    )


# --- Image & Cache Endpoints ---
@app.get("/api/cache/status")
def get_cache_status(setup_hash: str = ""):
    effective_hash = setup_hash.strip()
    if not effective_hash:
        try:
            settings = load_settings()
            telescope = Telescope(**settings.get("telescope") or default_section("telescope"))
            camera = Camera(
                **settings.get("camera") or default_section("camera")
            )
            fov_info = compute_fov_and_setup(telescope, camera, settings)
            effective_hash = fov_info["setup_hash"]
        except Exception:
            effective_hash = ""
    return get_cache_status_info(CACHE_DIR, setup_hash=effective_hash or None)


@app.get("/api/cache/sky-images")
def get_cached_sky_images(setup_hash: str = ""):
    settings = load_settings()
    effective_hash = setup_hash.strip()
    fallback_fov = 1.0
    try:
        telescope = Telescope(**settings.get("telescope") or default_section("telescope"))
        camera = Camera(
            **settings.get("camera") or default_section("camera")
        )
        fov_info = compute_fov_and_setup(telescope, camera, settings)
        fallback_fov = float(fov_info.get("default_download_fov") or 1.0)
        if not effective_hash:
            effective_hash = fov_info.get("setup_hash", "")
    except Exception:
        pass

    images = list_cached_sky_images(
        cache_dir=CACHE_DIR,
        settings=settings,
        active_setup_hash=effective_hash or None,
        fallback_fov=fallback_fov,
    )
    return JSONResponse(content={"images": images})


@app.post("/api/cache/purge")
def purge_cache(include_previews: bool = False):
    purge_image_cache(CACHE_DIR, include_previews=include_previews)
    return {"status": "purged"}


@app.post("/api/fetch-custom-image")
async def fetch_custom_image(req: FetchImageRequest):
    # RA and Dec are parsed independently: numeric values/strings are degrees,
    # sexagesimal RA strings are hours. Bad input is a 400, not a 500.
    try:
        ra_deg, dec_deg = parse_ra_dec(req.ra, req.dec)
    except CoordinateParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    effective_fov = max(float(req.fov), 0.25)
    setup_hash = get_custom_coord_hash(
        ra_deg, dec_deg, effective_fov, req.resolution, req.source
    )
    name = f"RADEC_{ra_deg:.3f}_{dec_deg:.3f}"
    try:
        url = await download_image(
            ra_deg,
            dec_deg,
            effective_fov,
            name,
            setup_hash,
            resolution=req.resolution,
            source=req.source,
            timeout=req.timeout,
        )
        save_custom_image_meta(
            setup_hash=setup_hash,
            ra=ra_deg,
            dec=dec_deg,
            fov=effective_fov,
            resolution=req.resolution,
            source=req.source,
            cache_dir=CACHE_DIR,
        )
        return {
            "url": url,
            "status": "cached",
            "image_fov": effective_fov,
            "resolution": req.resolution,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/download-object")
async def download_object_endpoint(request: Request):
    try:
        data = await request.json()
        req_settings = data["settings"]
        override_fov = data.get("fov", req_settings.get("fov"))
        override_resolution = data.get("resolution")
        telescope = Telescope(**req_settings["telescope"])
        camera = Camera(**req_settings["camera"])
        fov_info = compute_fov_and_setup(
            telescope,
            camera,
            req_settings,
            override_fov=override_fov,
            override_resolution=override_resolution,
        )

        obj = data["object"]
        url = await download_image(
            obj["ra"],
            obj["dec"],
            fov_info["download_fov"],
            obj["name"],
            fov_info["setup_hash"],
            resolution=fov_info["img_res"],
            source=fov_info["img_source"],
            timeout=fov_info["img_timeout"],
        )
        return {
            "url": url,
            "status": "cached",
            "image_fov": fov_info["download_fov"],
            "resolution": fov_info["img_res"],
            "sensor_fov": fov_info["sensor_fov"],
            "fov_rectangle": fov_info["fov_rect"].model_dump(),
            "setup_hash": fov_info["setup_hash"],
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/sky_atlas/{filename}")
async def get_sky_atlas_file(filename: str, v: str = ""):
    try:
        _, atlas_dir, _ = resolve_active_atlas_dir(CACHE_DIR)
        if not atlas_dir:
            return JSONResponse(content={"error": "Sky atlas not found"}, status_code=404)
        filepath = resolve_safe_dir_file(atlas_dir, filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not os.path.isfile(filepath):
        return JSONResponse(content={"error": "File not found"}, status_code=404)

    cache_ctrl = (
        "public, max-age=31536000, immutable"
        if (v and filename.endswith(".webp"))
        else "no-cache"
    )
    return FileResponse(filepath, headers={"Cache-Control": cache_ctrl})


@app.get("/cache/{setup_hash}/{image_filename}")
async def get_cached_image(setup_hash: str, image_filename: str):
    try:
        filepath = resolve_safe_cache_path(CACHE_DIR, setup_hash, image_filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not os.path.exists(filepath):
        return JSONResponse(content={"error": "File not found"}, status_code=404)
    return FileResponse(
        filepath, headers={"Cache-Control": "no-cache, no-store, must-revalidate"}
    )


# --- User Sky Images Endpoints ---
@app.get("/api/user-images")
async def get_user_sky_images(rescan: bool = False):
    settings = load_settings()
    folder = get_user_images_folder(settings)
    if not folder:
        return JSONResponse(content={"folder": "", "images": [], "errors": []})
    try:
        result = await asyncio.to_thread(
            user_image_manager.scan_folder, folder, settings, bool(rescan)
        )
        return JSONResponse(content=result)
    except ValueError as exc:
        print(f"User sky images folder warning: {exc}")
        return JSONResponse(
            content={"folder": folder, "images": [], "errors": [str(exc)]}
        )
    except Exception as exc:
        print(f"Unexpected error scanning user sky images: {exc}")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/user-images/scan-progress")
async def get_user_sky_images_scan_progress():
    return JSONResponse(content=user_image_manager.get_scan_progress())


@app.post("/api/user-images/folder")
async def set_user_sky_images_folder(request: Request):
    data = await request.json()
    folder = str((data or {}).get("folder") or "").strip()
    settings = load_settings()
    enforce_server_mode_restrictions(settings, {"user_images_folder": folder})

    if not folder:
        updated = merge_settings_update(settings, {"user_images_folder": ""})
        save_settings(updated)
        fallback = get_user_images_folder(updated)
        try:
            return JSONResponse(
                content=await asyncio.to_thread(
                    user_image_manager.scan_folder, fallback, updated, True
                )
            )
        except ValueError as exc:
            return JSONResponse(
                content={"folder": fallback, "images": [], "errors": [str(exc)]}
            )

    try:
        scan_result = await asyncio.to_thread(
            user_image_manager.scan_folder, folder, settings, True
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        print(f"Error setting user images folder: {exc}")
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    resolved_folder = scan_result["folder"]
    updated = merge_settings_update(settings, {"user_images_folder": resolved_folder})
    save_settings(updated)
    return JSONResponse(content=scan_result)


@app.post("/api/user-images/pick-folder")
async def pick_user_sky_images_folder(request: Request):
    body = {}
    try:
        raw = await request.body()
        if raw:
            parsed = await request.json()
            if isinstance(parsed, dict):
                body = parsed
    except Exception:
        body = {}

    if SERVER_MODE:
        raise ServerModeRestrictionError(
            "The native folder picker is disabled in server mode (MSO_SERVER_MODE)."
        )
    settings = load_settings()
    current_folder = get_user_images_folder(settings)
    auto_apply = body.get("auto_apply", True) is not False

    dialog_res = await asyncio.to_thread(open_native_folder_dialog, current_folder)
    if (
        not dialog_res.get("supported")
        or dialog_res.get("cancelled")
        or not dialog_res.get("folder")
    ):
        return JSONResponse(content=dialog_res)

    chosen_folder = dialog_res["folder"]
    if not auto_apply:
        return JSONResponse(content=dialog_res)

    try:
        scan_result = await asyncio.to_thread(
            user_image_manager.scan_folder, chosen_folder, settings, True
        )
        updated = merge_settings_update(
            settings, {"user_images_folder": scan_result["folder"]}
        )
        save_settings(updated)
        return JSONResponse(content={**dialog_res, "scan": scan_result})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        print(f"Error scanning picked user folder: {exc}")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/user-images/override")
@app.patch("/api/user-images/override")
async def save_user_sky_image_override(request: Request):
    data = await request.json()
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Invalid override payload")

    override_key = str(data.get("override_key") or "").strip()
    patch = data.get("patch")
    if not override_key or not isinstance(patch, dict):
        raise HTTPException(
            status_code=400, detail="Both 'override_key' and 'patch' are required"
        )

    try:
        saved = await asyncio.to_thread(
            user_image_manager.save_override, override_key, patch
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    settings = load_settings()
    folder = get_user_images_folder(settings)
    scan_res = {"folder": folder, "images": [], "errors": []}
    if folder:
        try:
            scan_res = await asyncio.to_thread(
                user_image_manager.scan_folder, folder, settings, False
            )
        except Exception as exc:
            print(f"Warning rescanning after override save: {exc}")

    return JSONResponse(content={"status": "ok", "override": saved, **scan_res})


@app.post("/api/user-images/convert-upload")
async def convert_uploaded_user_sky_image(file: UploadFile = File(...)):
    filename = os.path.basename(file.filename or "image.fits")
    max_bytes = 260 * 1024 * 1024
    raw_bytes = await file.read(max_bytes + 1)
    if len(raw_bytes) > max_bytes:
        raise HTTPException(
            status_code=413, detail="Uploaded image exceeds 260 MB size limit"
        )
    settings = load_settings()
    try:
        item = await asyncio.to_thread(
            user_image_manager.convert_uploaded_astro_file,
            filename,
            raw_bytes,
            settings,
        )
        return JSONResponse(content=item)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        print(f"Error converting uploaded astro image '{filename}': {exc}")
        raise HTTPException(
            status_code=500, detail=f"Failed to process '{filename}': {exc}"
        ) from exc


@app.get("/api/user-images/file/{image_id}")
async def serve_user_sky_image_file(image_id: str):
    settings = load_settings()
    folder = get_user_images_folder(settings)
    if not folder:
        raise HTTPException(status_code=404, detail="No user image folder configured")

    filepath = user_image_manager.resolve_served_image_path(image_id, folder)
    if filepath is None:
        try:
            await asyncio.to_thread(
                user_image_manager.scan_folder, folder, settings, False
            )
            filepath = user_image_manager.resolve_served_image_path(image_id, folder)
        except Exception as exc:
            print(f"Error resolving user sky image {image_id}: {exc}")
            filepath = None

    if filepath is None:
        raise HTTPException(status_code=404, detail="User sky image not found")

    return FileResponse(
        filepath, headers={"Cache-Control": "public, max-age=3600"}
    )


@app.get("/api/user-images/preview/{preview_id}")
async def serve_uploaded_user_sky_preview(preview_id: str):
    filepath = user_image_manager.resolve_upload_preview_path(preview_id)
    if filepath is None:
        raise HTTPException(status_code=404, detail="Preview not found")
    return FileResponse(
        filepath, headers={"Cache-Control": "public, max-age=3600"}
    )


def _public_solver_config(ps_cfg: dict) -> dict:
    return {
        "astap_path": ps_cfg["astap_path"],
        "skyshot_path": ps_cfg["skyshot_path"],
        "skyshot_index_path": ps_cfg["skyshot_index_path"],
        "astrometry_api_url": ps_cfg["astrometry_api_url"],
        "has_astrometry_api_key": bool(ps_cfg["astrometry_api_key"]),
        "timeout_sec": ps_cfg["timeout_sec"],
    }


@app.get("/api/user-images/solver-status")
def get_user_images_solver_status():
    settings = load_settings()
    ps_cfg = normalize_plate_solver_settings(settings)
    status = plate_solver_registry.get_all_status(settings)
    return JSONResponse(
        content={
            **status,
            "config": _public_solver_config(ps_cfg),
        }
    )


@app.post("/api/user-images/solver-settings")
async def update_user_images_solver_settings(request: Request):
    data = await request.json()
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Invalid solver settings payload")

    settings = load_settings()
    ps_cfg = normalize_plate_solver_settings(settings)

    for path_key in ("astap_path", "skyshot_path", "skyshot_index_path"):
        if path_key in data and data[path_key] is not None:
            enforce_server_mode_restrictions(
                settings, {"plate_solver": {path_key: data[path_key]}}
            )
            ps_cfg[path_key] = str(data[path_key]).strip()
    if "astrometry_api_url" in data and data["astrometry_api_url"] is not None:
        try:
            ps_cfg["astrometry_api_url"] = validate_astrometry_api_url(
                str(data["astrometry_api_url"])
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if "astrometry_api_key" in data and data["astrometry_api_key"] is not None:
        ps_cfg["astrometry_api_key"] = str(data["astrometry_api_key"]).strip()
    if "timeout_sec" in data and data["timeout_sec"] is not None:
        try:
            ps_cfg["timeout_sec"] = max(10, min(300, int(data["timeout_sec"])))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Invalid timeout_sec") from exc

    # normalize_plate_solver_settings() already attached ps_cfg to settings. Saved
    # directly (not via merge_settings_update, which strips secrets by design).
    settings["plate_solver"] = ps_cfg
    updated = settings
    save_settings(updated)
    status = plate_solver_registry.get_all_status(updated)
    return JSONResponse(
        content={
            "status": "ok",
            **status,
            "config": _public_solver_config(ps_cfg),
        }
    )


def _skyshot_index_download_status(settings: dict) -> dict:
    skyshot = plate_solver_registry.skyshot
    return skyshot_index_downloader.get_status(
        settings,
        index_found=skyshot.resolve_index(settings) is not None,
        skyshot_exe=skyshot.resolve_executable(settings),
    )


@app.get("/api/user-images/skyshot-index")
def get_skyshot_index_download_status():
    settings = load_settings()
    normalize_plate_solver_settings(settings)
    return JSONResponse(content=_skyshot_index_download_status(settings))


@app.post("/api/user-images/skyshot-index/download")
def start_skyshot_index_download():
    # Fixed command and destination (configured index folder / MSO_SKYSHOT_INDEX /
    # user data dir); nothing in the request picks a path, so this is allowed in
    # server mode too.
    settings = load_settings()
    normalize_plate_solver_settings(settings)
    skyshot = plate_solver_registry.skyshot
    try:
        skyshot_index_downloader.start(
            settings,
            index_found=skyshot.resolve_index(settings) is not None,
            skyshot_exe=skyshot.resolve_executable(settings),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(
            status_code=500, detail=f"Could not start the Skyshot index download: {exc}"
        ) from exc
    return JSONResponse(content=_skyshot_index_download_status(settings))


@app.post("/api/user-images/skyshot-index/cancel")
def cancel_skyshot_index_download():
    skyshot_index_downloader.cancel()
    settings = load_settings()
    normalize_plate_solver_settings(settings)
    return JSONResponse(content=_skyshot_index_download_status(settings))


def _astap_download_status(settings: dict) -> dict:
    return astap_downloader.get_status(
        plate_solver_registry.astap.resolve_executable(settings)
    )


@app.get("/api/user-images/astap")
def get_astap_download_status():
    settings = load_settings()
    normalize_plate_solver_settings(settings)
    return JSONResponse(content=_astap_download_status(settings))


@app.post("/api/user-images/astap/download")
def start_astap_download():
    # Fixed, checksum-pinned SourceForge files unpacked into <user data dir>/astap;
    # nothing in the request picks a URL or path, so this is allowed in server mode too.
    settings = load_settings()
    normalize_plate_solver_settings(settings)
    try:
        astap_downloader.start(plate_solver_registry.astap.resolve_executable(settings))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(
            status_code=500, detail=f"Could not start the ASTAP download: {exc}"
        ) from exc
    return JSONResponse(content=_astap_download_status(settings))


@app.post("/api/user-images/astap/cancel")
def cancel_astap_download():
    astap_downloader.cancel()
    settings = load_settings()
    normalize_plate_solver_settings(settings)
    return JSONResponse(content=_astap_download_status(settings))


@app.post("/api/user-images/solve")
async def solve_local_user_sky_image(request: Request):
    data = await request.json()
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Invalid solve request payload")

    image_id = str(data.get("image_id") or "").strip()
    solver_name = str(data.get("solver") or "astap").strip().lower()
    hints = data.get("hints") if isinstance(data.get("hints"), dict) else {}

    settings = load_settings()
    folder = get_user_images_folder(settings)
    if not folder:
        raise HTTPException(status_code=400, detail="No user image folder configured")

    info = user_image_manager.resolve_original_image_info(image_id, folder)
    if info is None:
        await asyncio.to_thread(user_image_manager.scan_folder, folder, settings, False)
        info = user_image_manager.resolve_original_image_info(image_id, folder)
    if info is None:
        raise HTTPException(status_code=404, detail="Target user sky image not found")

    try:
        solver = plate_solver_registry.get_solver(solver_name)
        solved = await solver.solve_file(
            filepath=info["filepath"],
            width_px=info["width_px"],
            height_px=info["height_px"],
            settings=settings,
            hints=hints,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        print(f"Plate-solving error ({solver_name}) on {info['filename']}: {exc}")
        raise HTTPException(
            status_code=500, detail=f"Plate-solving failed: {exc}"
        ) from exc

    solved_tag = {
        "astap": "astap_solved",
        "skyshot": "skyshot_solved",
    }.get(solver_name, "astrometry_solved")
    await asyncio.to_thread(
        user_image_manager.save_override,
        info["override_key"],
        {
            "ra": solved["ra"],
            "dec": solved["dec"],
            "fov_w": solved["fov_w"],
            "fov_h": solved["fov_h"],
            "rotation_deg": solved["rotation_deg"],
            "flip_x": solved["flip_x"],
            "solved_source": solved_tag,
            "visible": True,
        },
    )
    scan_res = await asyncio.to_thread(
        user_image_manager.scan_folder, folder, settings, False
    )
    return JSONResponse(content={"status": "ok", "solved": solved, **scan_res})


@app.post("/api/user-images/solve-upload")
async def solve_uploaded_user_sky_image(
    file: UploadFile = File(...),
    solver: str = Form("astap"),
    hints_json: str = Form("{}"),
):
    filename = os.path.basename(file.filename or "image.jpg")
    max_bytes = 260 * 1024 * 1024
    raw_bytes = await file.read(max_bytes + 1)
    if len(raw_bytes) > max_bytes:
        raise HTTPException(
            status_code=413, detail="Uploaded image exceeds 260 MB size limit"
        )

    hints = {}
    if hints_json:
        try:
            parsed_h = json.loads(hints_json)
            if isinstance(parsed_h, dict):
                hints = parsed_h
        except Exception:
            hints = {}

    settings = load_settings()
    try:
        solver_obj = plate_solver_registry.get_solver(solver)
        solved = await solver_obj.solve_bytes(
            filename=filename,
            raw_bytes=raw_bytes,
            settings=settings,
            hints=hints,
        )
        return JSONResponse(content={"status": "ok", "solved": solved})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        print(f"Plate-solving upload error ({solver}) on {filename}: {exc}")
        raise HTTPException(
            status_code=500, detail=f"Plate-solving failed: {exc}"
        ) from exc


# --- N.I.N.A. Integration Endpoint ---
@app.post("/api/nina/framing")
async def send_to_nina(request: NinaFramingRequest):
    settings = load_settings()
    raw_nina_host = (
        settings.get("nina_host") or os.environ.get("NINA_HOST") or "localhost"
    )
    try:
        nina_host = validate_nina_host(raw_nina_host)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    coord_url = f"http://{nina_host}:1888/v2/api/framing/set-coordinates"
    rot_url = f"http://{nina_host}:1888/v2/api/framing/set-rotation"

    try:
        ra_deg, dec_deg = parse_ra_dec(request.ra, request.dec)
    except CoordinateParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        async with httpx.AsyncClient() as client:
            resp_coord = await client.get(
                coord_url,
                params={"RAangle": ra_deg, "DecAngle": dec_deg},
                timeout=2.0,
            )
            if resp_coord.status_code >= 400:
                raise HTTPException(
                    status_code=502,
                    detail=f"Coordinate error: {resp_coord.status_code}",
                )

            resp_rot = await client.get(
                rot_url, params={"rotation": -request.rotation}, timeout=2.0
            )
            if resp_rot.status_code >= 400:
                raise HTTPException(
                    status_code=502, detail=f"Rotation error: {resp_rot.status_code}"
                )

        return {"status": "success", "message": "Sent to N.I.N.A"}
    except HTTPException:
        raise
    except Exception as e:
        print(f"NINA Connection Error: {e}")
        raise HTTPException(status_code=502, detail="Could not connect to N.I.N.A.")


# --- Static Frontend Mount ---
# Only the built bundle is served. Serving raw frontend/ sources (the old fallback)
# produced a broken page; instead, explain how to build when dist/ is missing.
static_dir = get_resource_path("frontend/dist")
if os.path.isdir(static_dir):
    app.mount("/", StaticFiles(directory=static_dir, html=True), name="static")
else:
    print(f"WARNING: frontend bundle not found at {static_dir}. Run 'npm run build' in frontend/.")

    @app.get("/", include_in_schema=False)
    def frontend_missing():
        return JSONResponse(
            status_code=503,
            content={
                "detail": "Frontend bundle not built. Run 'npm ci && npm run build' in the frontend/ folder (or use install.bat / install.sh).",
            },
        )
