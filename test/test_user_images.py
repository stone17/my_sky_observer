import io
import math
import os
import sys

import numpy as np
import pytest
from astropy.io import fits
from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import backend.config as cfg
import backend.main as main_mod
from backend.image_service import get_cache_status_info, purge_image_cache
from backend.user_images_service import (
    DEG2RAD,
    SidecarWcsExtractor,
    UserImageManager,
    XmpAvmExtractor,
    compute_linear_wcs_footprint,
)


def test_linear_wcs_footprint_orientation_parity_and_offcenter_crpix():
    # 1. Standard North-Up, East-Left rectangular image (1000x600 at 3.6"/px = 0.001 deg/px -> 1.0 x 0.6 deg)
    fp0 = compute_linear_wcs_footprint(
        crval_ra_deg=83.822,
        crval_dec_deg=-5.391,
        crpix1=500.5,
        crpix2=300.5,
        cd_matrix=((-0.001, 0.0), (0.0, 0.001)),
        width_px=1000,
        height_px=600,
        y_origin_bottom=True,
    )
    assert fp0 is not None
    assert abs(fp0["ra"] - 83.822) < 1e-4
    assert abs(fp0["dec"] - (-5.391)) < 1e-4
    assert abs(fp0["fov_w"] - 1.0) < 1e-3
    assert abs(fp0["fov_h"] - 0.6) < 1e-3
    assert abs(fp0["rotation_deg"] - 0.0) < 1e-2 or abs(fp0["rotation_deg"] - 360.0) < 1e-2
    assert fp0["flip_x"] is False

    # 2. Rotated PA = +35 deg East of North (AVM rotation = +35 -> CROTA2 = -35)
    pa_deg = 35.0
    crota_rad = -pa_deg * DEG2RAD
    s = 0.002
    cd_rot = (
        (-s * math.cos(crota_rad), -s * math.sin(crota_rad)),
        (-s * math.sin(crota_rad), s * math.cos(crota_rad)),
    )
    fp_rot = compute_linear_wcs_footprint(
        crval_ra_deg=10.6847,
        crval_dec_deg=41.2687,
        crpix1=400.5,
        crpix2=250.5,
        cd_matrix=cd_rot,
        width_px=800,
        height_px=500,
        y_origin_bottom=True,
    )
    assert fp_rot is not None
    assert abs(fp_rot["rotation_deg"] - 35.0) < 0.05
    assert fp_rot["flip_x"] is False
    assert abs(fp_rot["fov_w"] - 1.6) < 0.01
    assert abs(fp_rot["fov_h"] - 1.0) < 0.01

    # 3. Horizontally mirrored image (East is Right -> positive CD1_1 with positive CD2_2)
    fp_flip = compute_linear_wcs_footprint(
        crval_ra_deg=180.0,
        crval_dec_deg=20.0,
        crpix1=250.5,
        crpix2=250.5,
        cd_matrix=((0.001, 0.0), (0.0, 0.001)),
        width_px=500,
        height_px=500,
        y_origin_bottom=True,
    )
    assert fp_flip is not None
    assert fp_flip["flip_x"] is True

    # 4. Off-center CRPIX (CRVAL at pixel 1,1 on a 1001x1001 image at equator, 0.002 deg/px)
    # Center pixel is (501, 501) -> +500 px right (-1.0 deg RA) and +500 px up (+1.0 deg Dec)
    fp_off = compute_linear_wcs_footprint(
        crval_ra_deg=100.0,
        crval_dec_deg=0.0,
        crpix1=1.0,
        crpix2=1.0,
        cd_matrix=((-0.002, 0.0), (0.0, 0.002)),
        width_px=1001,
        height_px=1001,
        y_origin_bottom=True,
    )
    assert fp_off is not None
    assert abs(fp_off["ra"] - 99.0) < 0.02
    assert abs(fp_off["dec"] - 1.0) < 0.02


def test_xmp_avm_extraction_with_reference_dimension_rescaling():
    # Simulated PixInsight / AstroBin XMP packet solved at 4000x3000, exported as 1000x750 JPEG
    xmp_packet = """<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>
    <x:xmpmeta xmlns:x="adobe:ns:meta/">
      <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
               xmlns:avm="http://www.communicatingastronomy.org/avm/1.0/">
        <rdf:Description avm:Spatial.CoordsystemProjection="TAN"
                         avm:Spatial.Rotation="22.5">
          <avm:Spatial.ReferenceValue>
            <rdf:Seq><rdf:li>314.75</rdf:li><rdf:li>44.33</rdf:li></rdf:Seq>
          </avm:Spatial.ReferenceValue>
          <avm:Spatial.ReferencePixel>
            <rdf:Seq><rdf:li>2000.5</rdf:li><rdf:li>1500.5</rdf:li></rdf:Seq>
          </avm:Spatial.ReferencePixel>
          <avm:Spatial.Scale>
            <rdf:Seq><rdf:li>-0.0005</rdf:li><rdf:li>0.0005</rdf:li></rdf:Seq>
          </avm:Spatial.Scale>
          <avm:Spatial.ReferenceDimension>
            <rdf:Seq><rdf:li>4000</rdf:li><rdf:li>3000</rdf:li></rdf:Seq>
          </avm:Spatial.ReferenceDimension>
        </rdf:Description>
      </rdf:RDF>
    </x:xmpmeta>"""

    fp = XmpAvmExtractor.parse_xmp_xml(xmp_packet, width_px=1000, height_px=750)
    assert fp is not None
    assert fp["meta_source"] == "avm_xmp"
    assert fp["is_plate_solved"] is True
    assert abs(fp["ra"] - 314.75) < 1e-3
    assert abs(fp["dec"] - 44.33) < 1e-3
    # Full field is 4000 * 0.0005 = 2.0 deg by 3000 * 0.0005 = 1.5 deg even after 4x resize
    assert abs(fp["fov_w"] - 2.0) < 0.01
    assert abs(fp["fov_h"] - 1.5) < 0.01
    assert abs(fp["rotation_deg"] - 22.5) < 0.05
    assert fp["flip_x"] is False


def test_astap_ini_and_wcs_sidecar_parsers():
    ini_content = """PLTSOLVD=T
CRPIX1=600.5
CRPIX2=400.5
CRVAL1=202.4696
CRVAL2=47.1952
CD1_1=-0.001
CD1_2=0.0
CD2_1=0.0
CD2_2=0.001
DIMENSIONS=1200 x 800
"""
    fp_ini = SidecarWcsExtractor.parse_astap_ini_text(ini_content, width_px=1200, height_px=800)
    assert fp_ini is not None
    assert fp_ini["meta_source"] == "astap_ini"
    assert abs(fp_ini["ra"] - 202.4696) < 1e-3
    assert abs(fp_ini["dec"] - 47.1952) < 1e-3
    assert abs(fp_ini["fov_w"] - 1.2) < 0.01
    assert abs(fp_ini["fov_h"] - 0.8) < 0.01

    hdr = fits.Header()
    hdr["CTYPE1"] = "RA---TAN"
    hdr["CTYPE2"] = "DEC--TAN"
    hdr["CRVAL1"] = 56.75
    hdr["CRVAL2"] = 24.12
    hdr["CRPIX1"] = 128.5
    hdr["CRPIX2"] = 128.5
    hdr["CD1_1"] = -0.005
    hdr["CD1_2"] = 0.0
    hdr["CD2_1"] = 0.0
    hdr["CD2_2"] = 0.005
    fp_wcs = SidecarWcsExtractor.parse_wcs_bytes(
        hdr.tostring(sep="\n").encode("ascii"), width_px=256, height_px=256
    )
    assert fp_wcs is not None
    assert fp_wcs["meta_source"] == "sidecar_wcs"
    assert abs(fp_wcs["fov_w"] - 1.28) < 0.01


def test_fits_sip_ignored_preview_isolation_and_folder_scan(tmp_path):
    photo_dir = tmp_path / "my_astro_photos"
    photo_dir.mkdir()
    cache_dir = tmp_path / "image_cache"
    cache_dir.mkdir()
    overrides_file = tmp_path / "user_sky_images.json"

    # 1. Planar 3-channel linear float32 FITS with TAN-SIP distortion keywords (must ignore SIP)
    rng = np.random.default_rng(42)
    linear_rgb = (rng.uniform(0.0005, 0.0015, size=(3, 120, 180))).astype(np.float32)
    linear_rgb[:, 55:65, 85:95] = 0.85  # bright nebula core
    fhdr = fits.Header()
    fhdr["OBJECT"] = "NGC 7000"
    fhdr["CTYPE1"] = "RA---TAN-SIP"
    fhdr["CTYPE2"] = "DEC--TAN-SIP"
    fhdr["CRVAL1"] = 314.68
    fhdr["CRVAL2"] = 44.32
    fhdr["CRPIX1"] = 90.5
    fhdr["CRPIX2"] = 60.5
    fhdr["CD1_1"] = -0.01
    fhdr["CD1_2"] = 0.0
    fhdr["CD2_1"] = 0.0
    fhdr["CD2_2"] = 0.01
    fhdr["A_ORDER"] = 2
    fhdr["A_2_0"] = 9.99  # huge synthetic SIP term to verify distortion is strictly ignored
    fhdr["B_ORDER"] = 2
    fhdr["B_0_2"] = -9.99
    fits.PrimaryHDU(data=linear_rgb, header=fhdr).writeto(photo_dir / "ngc7000_master.fits")

    # 2. Unsolved FITS capture header fallback (OBJCTRA + OBJCTDEC + FOCALLEN + XPIXSZ)
    cap_hdr = fits.Header()
    cap_hdr["OBJECT"] = "M 42"
    cap_hdr["OBJCTRA"] = "05 35 17.3"
    cap_hdr["OBJCTDEC"] = "-05 23 28"
    cap_hdr["FOCALLEN"] = 500.0
    cap_hdr["XPIXSZ"] = 3.76
    cap_hdr["YPIXSZ"] = 3.76
    cap_hdr["POSANG"] = 18.0
    cap_data = np.full((100, 150), 1200, dtype=np.uint16)
    fits.PrimaryHDU(data=cap_data, header=cap_hdr).writeto(photo_dir / "m42_sub.fit")

    # 3. JPEG with embedded XMP AVM metadata
    xmp_bytes = b"""<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>
    <x:xmpmeta xmlns:x="adobe:ns:meta/">
      <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
               xmlns:avm="http://www.communicatingastronomy.org/avm/1.0/">
        <rdf:Description>
          <avm:Spatial.ReferenceValue><rdf:Seq><rdf:li>10.6847</rdf:li><rdf:li>41.2687</rdf:li></rdf:Seq></avm:Spatial.ReferenceValue>
          <avm:Spatial.Scale><rdf:Seq><rdf:li>-0.01</rdf:li><rdf:li>0.01</rdf:li></rdf:Seq></avm:Spatial.Scale>
          <avm:Spatial.Rotation>15.0</avm:Spatial.Rotation>
        </rdf:Description>
      </rdf:RDF>
    </x:xmpmeta><?xpacket end="w"?>"""
    buf = io.BytesIO()
    Image.new("RGB", (200, 120), color=(30, 50, 90)).save(buf, format="JPEG", quality=85)
    raw_jpg = buf.getvalue()
    # Inject XMP APP1-compatible payload before EOI so binary XMP scanner finds it cleanly
    jpg_with_xmp = raw_jpg[:-2] + xmp_bytes + raw_jpg[-2:]
    (photo_dir / "andromeda_xmp.jpg").write_bytes(jpg_with_xmp)

    # 4. 16-bit grayscale TIFF with companion ASTAP .ini sidecar
    arr16 = np.linspace(1000, 45000, 80 * 100, dtype=np.uint16).reshape(80, 100)
    Image.fromarray(arr16).save(photo_dir / "m51_stack.tif")
    (photo_dir / "m51_stack.ini").write_text(
        "PLTSOLVD=T\nCRPIX1=50.5\nCRPIX2=40.5\nCRVAL1=202.47\nCRVAL2=47.19\n"
        "CDELT1=-0.008\nCDELT2=0.008\nCROTA2=0.0\nDIMENSIONS=100 x 80\n",
        encoding="utf-8",
    )

    # 5. Plain untagged JPEG named after catalog object -> filename match fallback
    Image.new("RGB", (160, 100), color=(15, 20, 35)).save(photo_dir / "M45_pleiades.jpg")

    # 6. Completely untagged JPEG with non-catalog name -> unmapped (mapped=False)
    Image.new("RGB", (120, 90), color=(10, 12, 18)).save(photo_dir / "backyard_test.jpg")

    mgr = UserImageManager(cache_dir=str(cache_dir), overrides_file=str(overrides_file))
    settings = {
        "telescope": {"focal_length": 400.0},
        "camera": {"sensor_width": 23.5, "sensor_height": 15.6},
    }
    res = mgr.scan_folder(str(photo_dir), settings=settings)
    assert res["errors"] == []
    by_name = {it["filename"]: it for it in res["images"]}
    assert len(by_name) == 6

    # Check FITS WCS item (SIP ignored -> exact 1.80 x 1.20 deg)
    f_item = by_name["ngc7000_master.fits"]
    assert f_item["mapped"] is True
    assert f_item["meta_source"] == "fits_wcs"
    assert abs(f_item["fov_w"] - 1.80) < 0.01
    assert abs(f_item["fov_h"] - 1.20) < 0.01
    preview_file = mgr.resolve_served_image_path(f_item["id"], str(photo_dir))
    assert preview_file is not None and preview_file.endswith(".webp") and os.path.isfile(preview_file)

    # Check unsolved FITS capture header item
    sub_item = by_name["m42_sub.fit"]
    assert sub_item["mapped"] is True
    assert sub_item["meta_source"] == "fits_header"
    assert abs(sub_item["rotation_deg"] - 18.0) < 0.1

    # Check XMP JPEG item
    xmp_item = by_name["andromeda_xmp.jpg"]
    assert xmp_item["mapped"] is True
    assert xmp_item["meta_source"] == "avm_xmp"
    assert abs(xmp_item["fov_w"] - 2.0) < 0.01
    assert abs(xmp_item["rotation_deg"] - 15.0) < 0.1

    # Check 16-bit TIFF + ASTAP .ini item
    tif_item = by_name["m51_stack.tif"]
    assert tif_item["mapped"] is True
    assert tif_item["meta_source"] == "astap_ini"
    tif_preview = mgr.resolve_served_image_path(tif_item["id"], str(photo_dir))
    assert tif_preview is not None and tif_preview.endswith(".webp")

    # Check filename catalog match item
    fn_item = by_name["M45_pleiades.jpg"]
    assert fn_item["mapped"] is True
    assert fn_item["meta_source"] == "filename"
    assert fn_item["needs_review"] is True

    # Check unmapped item
    un_item = by_name["backyard_test.jpg"]
    assert un_item["mapped"] is False
    assert un_item["meta_source"] == "unmapped"

    # Verify _user_sky_previews is isolated from survey image cache counts and survey cache purge
    assert get_cache_status_info(str(cache_dir))["count"] == 0
    purge_image_cache(str(cache_dir), include_atlas=False)
    assert os.path.isfile(preview_file)


def test_user_images_api_endpoints_overrides_and_security(tmp_path, monkeypatch):
    user_settings_file = tmp_path / "settings_user.yaml"
    fav_file = tmp_path / "favorites.yaml"
    cache_dir = tmp_path / "image_cache"
    overrides_file = tmp_path / "overrides.json"
    photo_dir = tmp_path / "photos"
    outside_dir = tmp_path / "outside"
    photo_dir.mkdir()
    outside_dir.mkdir()

    Image.new("RGB", (240, 160), color=(40, 60, 100)).save(photo_dir / "custom_field.png")
    secret_file = outside_dir / "secret.png"
    Image.new("RGB", (64, 64), color=(255, 0, 0)).save(secret_file)

    from functools import partial

    monkeypatch.setattr(
        main_mod,
        "load_settings",
        partial(cfg.load_settings, user_file=str(user_settings_file), favorites_file=str(fav_file)),
    )
    monkeypatch.setattr(
        main_mod,
        "save_settings",
        partial(cfg.save_settings, user_file=str(user_settings_file), favorites_file=str(fav_file)),
    )
    cfg.invalidate_settings_cache()

    isolated_mgr = UserImageManager(cache_dir=str(cache_dir), overrides_file=str(overrides_file))
    monkeypatch.setattr(main_mod, "user_image_manager", isolated_mgr)

    client = TestClient(main_mod.app)

    # 1. Invalid / missing folder returns 400
    bad_res = client.post("/api/user-images/folder", json={"folder": str(tmp_path / "nonexistent")})
    assert bad_res.status_code == 400

    # 2. Configure valid folder -> persists in settings and scans custom_field.png
    set_res = client.post("/api/user-images/folder", json={"folder": str(photo_dir)})
    assert set_res.status_code == 200
    payload = set_res.json()
    assert payload["folder"] == str(photo_dir)
    assert len(payload["images"]) == 1
    img0 = payload["images"][0]
    assert img0["mapped"] is False

    # 3. Manual coordinate & FOV override maps the image onto the sky view
    ov_res = client.post(
        "/api/user-images/override",
        json={
            "override_key": img0["override_key"],
            "patch": {
                "label": "Cygnus Wall",
                "ra": 314.8,
                "dec": 43.9,
                "fov_w": 2.4,
                "fov_h": 1.6,
                "rotation_deg": 90.0,
                "flip_x": True,
            },
        },
    )
    assert ov_res.status_code == 200
    mapped_img = ov_res.json()["images"][0]
    assert mapped_img["mapped"] is True
    assert mapped_img["meta_source"] == "manual"
    assert mapped_img["label"] == "Cygnus Wall"
    assert abs(mapped_img["fov_w"] - 2.4) < 1e-4
    assert mapped_img["flip_x"] is True

    # 4. Serve mapped image bytes safely & reject path traversal / unknown IDs
    file_res = client.get(f"/api/user-images/file/{mapped_img['id']}")
    assert file_res.status_code == 200
    assert len(file_res.content) > 50

    assert client.get("/api/user-images/file/00000000000000000000").status_code == 404
    assert client.get("/api/user-images/file/../../outside/secret.png").status_code == 404

    # 5. Browser-fallback FITS upload conversion endpoint
    fhdr = fits.Header()
    fhdr["CTYPE1"] = "RA---TAN"
    fhdr["CTYPE2"] = "DEC--TAN"
    fhdr["CRVAL1"] = 10.68
    fhdr["CRVAL2"] = 41.27
    fhdr["CRPIX1"] = 32.5
    fhdr["CRPIX2"] = 32.5
    fhdr["CD1_1"] = -0.02
    fhdr["CD1_2"] = 0.0
    fhdr["CD2_1"] = 0.0
    fhdr["CD2_2"] = 0.02
    fbuf = io.BytesIO()
    fits.PrimaryHDU(data=np.ones((64, 64), dtype=np.uint16) * 5000, header=fhdr).writeto(fbuf)

    up_res = client.post(
        "/api/user-images/convert-upload",
        files={"file": ("browser_m31.fits", fbuf.getvalue(), "application/fits")},
    )
    assert up_res.status_code == 200
    up_item = up_res.json()
    assert up_item["mapped"] is True
    assert up_item["meta_source"] == "fits_wcs"
    prev_res = client.get(up_item["url"])
    assert prev_res.status_code == 200
    assert prev_res.content[:4] == b"RIFF"  # WebP RIFF header

    # 6. Clearing folder disables serving previous image IDs
    clr_res = client.post("/api/user-images/folder", json={"folder": ""})
    assert clr_res.status_code == 200
    assert client.get(f"/api/user-images/file/{mapped_img['id']}").status_code == 404


def test_astap_cli_solver_spd_hours_autofov_fallback_and_clean_folder(tmp_path, monkeypatch):
    import asyncio
    import subprocess
    import backend.plate_solver as ps_mod
    from backend.plate_solver import AstapCliSolver

    fake_exe = tmp_path / "astap_cli.exe"
    fake_exe.write_bytes(b"MZ")

    photo_dir = tmp_path / "user_photos"
    photo_dir.mkdir()
    img_path = photo_dir / "M31_cropped.jpg"
    Image.new("RGB", (600, 400), color=(20, 30, 50)).save(img_path)

    recorded_cmds = []

    def fake_subprocess_run(cmd, **kwargs):
        recorded_cmds.append(list(cmd))
        out_idx = cmd.index("-o")
        out_base = cmd[out_idx + 1]
        fov_arg = cmd[cmd.index("-fov") + 1]

        if fov_arg != "0":
            # Simulate fixed rig-FOV pass failing on a heavily cropped export
            with open(f"{out_base}.ini", "w", encoding="utf-8") as f:
                f.write("PLTSOLVD=F\nWARNING=Scale mismatch on cropped image\n")
        else:
            # Auto-FOV (-fov 0) pass succeeds
            with open(f"{out_base}.ini", "w", encoding="utf-8") as f:
                f.write(
                    "PLTSOLVD=T\n"
                    "CRPIX1=300.5\nCRPIX2=200.5\n"
                    "CRVAL1=10.6847\nCRVAL2=41.2687\n"
                    "CD1_1=-0.0015\nCD1_2=0.0\nCD2_1=0.0\nCD2_2=0.0015\n"
                    "DIMENSIONS=600 x 400\n"
                )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(ps_mod.subprocess, "run", fake_subprocess_run)

    solver = AstapCliSolver()
    settings = {
        "plate_solver": {"astap_path": str(fake_exe), "timeout_sec": 30},
        "telescope": {"focal_length": 400.0},
        "camera": {"sensor_width": 23.5, "sensor_height": 15.6},
    }

    solved = asyncio.run(
        solver.solve_file(
            filepath=str(img_path),
            width_px=600,
            height_px=400,
            settings=settings,
        )
    )

    assert len(recorded_cmds) == 2
    # Pass 1 used filename-matched M 31 hints in ASTAP hours (-ra) and South Polar Distance (-spd = dec + 90)
    cmd1 = recorded_cmds[0]
    ra_hours = float(cmd1[cmd1.index("-ra") + 1])
    spd_deg = float(cmd1[cmd1.index("-spd") + 1])
    assert abs(ra_hours - (10.6847 / 15.0)) < 0.02
    assert abs(spd_deg - (41.2687 + 90.0)) < 0.05

    # Pass 2 retried with -fov 0 and solved the cropped image
    assert recorded_cmds[1][recorded_cmds[1].index("-fov") + 1] == "0"
    assert solved["meta_source"] == "astap_solved"
    assert solved["is_plate_solved"] is True
    assert abs(solved["fov_w"] - 0.9) < 0.01
    assert abs(solved["fov_h"] - 0.6) < 0.01

    # User's photo directory was never polluted with temporary .ini or .wcs files
    assert os.listdir(photo_dir) == ["M31_cropped.jpg"]


def test_astrometry_net_solver_downscaled_upload_and_wcs_rescale(tmp_path, monkeypatch):
    import asyncio
    import backend.plate_solver as ps_mod
    from backend.plate_solver import AstrometryNetSolver

    # Large 2400x1600 JPEG -> solver downscales to 1600x1067 before uploading
    img_path = tmp_path / "edited_sho.jpg"
    Image.new("RGB", (2400, 1600), color=(25, 45, 70)).save(img_path)

    async def fast_sleep(_delay):
        return None

    monkeypatch.setattr(ps_mod.asyncio, "sleep", fast_sleep)

    class FakeResp:
        def __init__(self, status_code=200, payload=None, content=b""):
            self.status_code = status_code
            self._payload = payload or {}
            self.content = content

        def json(self):
            return self._payload

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, data=None, files=None):
            if url.endswith("/api/login"):
                return FakeResp(200, {"status": "success", "session": "sess_abc"})
            if url.endswith("/api/upload"):
                req_cfg = __import__("json").loads(data["request-json"])
                assert req_cfg["publicly_visible"] == "n"
                assert "file" in files
                return FakeResp(200, {"status": "success", "subid": 77})
            return FakeResp(404)

        async def get(self, url):
            if url.endswith("/api/submissions/77"):
                return FakeResp(200, {"jobs": [501]})
            if url.endswith("/api/jobs/501"):
                return FakeResp(200, {"status": "success"})
            if url.endswith("/wcs_file/501"):
                # Astrometry.net top-down JPEG WCS on downscaled 1600x1067 upload:
                # 1600 * 0.002 = 3.20 deg width, 1067 * 0.002 = 2.134 deg height, North Up East Left
                hdr = fits.Header()
                hdr["COMMENT"] = "Created by the Astrometry.net suite"
                hdr["IMAGEW"] = 1600
                hdr["IMAGEH"] = 1067
                hdr["CTYPE1"] = "RA---TAN"
                hdr["CTYPE2"] = "DEC--TAN"
                hdr["CRVAL1"] = 83.822
                hdr["CRVAL2"] = -5.391
                hdr["CRPIX1"] = 800.5
                hdr["CRPIX2"] = 534.0
                hdr["CD1_1"] = -0.002
                hdr["CD1_2"] = 0.0
                hdr["CD2_1"] = 0.0
                hdr["CD2_2"] = -0.002  # Top-down JPEG: +y is South (-Dec)
                return FakeResp(200, content=hdr.tostring(sep="\n").encode("ascii"))
            return FakeResp(404)

    monkeypatch.setattr(ps_mod.httpx, "AsyncClient", FakeAsyncClient)

    solver = AstrometryNetSolver()
    settings = {
        "plate_solver": {
            "astrometry_api_key": "test_secret_key",
            "astrometry_api_url": "https://nova.astrometry.net",
            "timeout_sec": 30,
        }
    }
    solved = asyncio.run(solver.solve_file(str(img_path), settings=settings))
    assert solved["meta_source"] == "astrometry_solved"
    assert solved["is_plate_solved"] is True
    assert abs(solved["ra"] - 83.822) < 0.01
    assert abs(solved["dec"] - (-5.391)) < 0.01
    assert abs(solved["fov_w"] - 3.20) < 0.02
    assert abs(solved["fov_h"] - 2.134) < 0.02
    assert abs(solved["rotation_deg"] - 0.0) < 0.1 or abs(solved["rotation_deg"] - 360.0) < 0.1
    assert solved["flip_x"] is False


def test_solver_api_endpoints_and_persisted_solved_badge(tmp_path, monkeypatch):
    from functools import partial

    user_settings_file = tmp_path / "settings_user.yaml"
    fav_file = tmp_path / "favorites.yaml"
    cache_dir = tmp_path / "image_cache"
    overrides_file = tmp_path / "overrides.json"
    photo_dir = tmp_path / "photos"
    photo_dir.mkdir()

    img_buf = io.BytesIO()
    Image.new("RGB", (320, 200), color=(30, 40, 60)).save(img_buf, format="JPEG")
    raw_jpg = img_buf.getvalue()
    (photo_dir / "mystery_nebula.jpg").write_bytes(raw_jpg)

    monkeypatch.setattr(
        main_mod,
        "load_settings",
        partial(cfg.load_settings, user_file=str(user_settings_file), favorites_file=str(fav_file)),
    )
    monkeypatch.setattr(
        main_mod,
        "save_settings",
        partial(cfg.save_settings, user_file=str(user_settings_file), favorites_file=str(fav_file)),
    )
    cfg.invalidate_settings_cache()

    isolated_mgr = UserImageManager(cache_dir=str(cache_dir), overrides_file=str(overrides_file))
    monkeypatch.setattr(main_mod, "user_image_manager", isolated_mgr)

    async def mock_solve_file(filepath, width_px=0, height_px=0, settings=None, hints=None):
        return {
            "ra": 274.7,
            "dec": -13.8,
            "fov_w": 1.6,
            "fov_h": 1.0,
            "rotation_deg": 45.0,
            "flip_x": False,
            "meta_source": "astap_solved",
            "is_plate_solved": True,
        }

    async def mock_solve_bytes(filename, raw_bytes, settings=None, hints=None):
        return {
            "ra": 83.63,
            "dec": 22.01,
            "fov_w": 0.8,
            "fov_h": 0.5,
            "rotation_deg": 12.0,
            "flip_x": False,
            "meta_source": "astrometry_solved",
            "is_plate_solved": True,
        }

    monkeypatch.setattr(main_mod.plate_solver_registry.astap, "solve_file", mock_solve_file)
    monkeypatch.setattr(main_mod.plate_solver_registry.astrometry, "solve_bytes", mock_solve_bytes)

    client = TestClient(main_mod.app)

    # 1. Validate solver settings endpoint & SSRF scheme rejection
    bad_url_res = client.post(
        "/api/user-images/solver-settings",
        json={"astrometry_api_url": "file:///etc/passwd"},
    )
    assert bad_url_res.status_code == 400

    ok_cfg_res = client.post(
        "/api/user-images/solver-settings",
        json={
            "astrometry_api_key": "my_nova_key",
            "astrometry_api_url": "https://nova.astrometry.net",
            "timeout_sec": 90,
        },
    )
    assert ok_cfg_res.status_code == 200
    assert ok_cfg_res.json()["config"]["has_astrometry_api_key"] is True
    assert ok_cfg_res.json()["astrometry_net"]["available"] is True

    # 2. Configure folder & solve unmapped local photo -> persists astap_solved badge
    scan_res = client.post("/api/user-images/folder", json={"folder": str(photo_dir)})
    img_id = scan_res.json()["images"][0]["id"]

    solve_res = client.post(
        "/api/user-images/solve",
        json={"image_id": img_id, "solver": "astap"},
    )
    assert solve_res.status_code == 200
    solved_item = solve_res.json()["images"][0]
    assert solved_item["mapped"] is True
    assert solved_item["meta_source"] == "astap_solved"
    assert solved_item["is_plate_solved"] is True
    assert abs(solved_item["ra"] - 274.7) < 1e-4

    # 3. Solve uploaded browser-folder photo via solve-upload
    up_solve = client.post(
        "/api/user-images/solve-upload",
        data={"solver": "astrometry_net", "hints_json": "{}"},
        files={"file": ("crab.jpg", raw_jpg, "image/jpeg")},
    )
    assert up_solve.status_code == 200
    assert up_solve.json()["solved"]["meta_source"] == "astrometry_solved"



def test_large_and_non_8bit_images_get_capped_webp_previews(tmp_path):
    """Regression: the sky map redraws served images every frame, so nothing above
    MAX_PREVIEW_DIM_PX (or in a 16-bit mode) may be served as the original file."""
    from backend.user_images_service import MAX_PREVIEW_DIM_PX

    photo_dir = tmp_path / "photos"
    photo_dir.mkdir()
    cache_dir = tmp_path / "image_cache"
    cache_dir.mkdir()

    big_w = MAX_PREVIEW_DIM_PX + 200  # between the cap and the old 2560 px threshold
    Image.new("RGB", (big_w, 1100), color=(40, 60, 90)).save(photo_dir / "big_rgb.jpg")
    palette_png = Image.new("P", (big_w, 900))
    palette_png.putpalette([0, 0, 0, 200, 30, 30] + [0] * (254 * 3))
    palette_png.paste(1, (0, 0, big_w, 900))
    palette_png.save(photo_dir / "big_palette.png")
    arr16 = np.linspace(500, 60000, 300 * 400, dtype=np.uint16).reshape(300, 400)
    Image.fromarray(arr16).save(photo_dir / "small_16bit.png")
    Image.new("RGB", (800, 600), color=(10, 20, 30)).save(photo_dir / "small_rgb.jpg")

    mgr = UserImageManager(
        cache_dir=str(cache_dir), overrides_file=str(tmp_path / "overrides.json")
    )
    res = mgr.scan_folder(str(photo_dir))
    assert res["errors"] == []
    by_name = {it["filename"]: it for it in res["images"]}

    for name in ("big_rgb.jpg", "big_palette.png", "small_16bit.png"):
        served = mgr.resolve_served_image_path(by_name[name]["id"], str(photo_dir))
        assert served is not None and served.endswith(".webp"), name
        with Image.open(served) as prev:
            assert max(prev.size) <= MAX_PREVIEW_DIM_PX
            assert prev.mode == "RGB"
            if name == "big_palette.png":
                # palette indices must be mapped to colours, not auto-stretched
                r, g, b = prev.getpixel((10, 10))
                assert r > 150 and g < 80 and b < 80
        # reported dimensions stay those of the original (used for WCS geometry)
        assert by_name[name]["width_px"] in (big_w, 400)

    small = mgr.resolve_served_image_path(by_name["small_rgb.jpg"]["id"], str(photo_dir))
    assert small == str(photo_dir / "small_rgb.jpg")


def test_linear_float_stack_with_negative_outlier_is_still_stretched():
    """A single negative calibration pixel must not change how a linear stack is stretched."""
    import numpy as np
    from backend.user_images_service import _astro_array_to_uint8_rgb

    rng = np.random.default_rng(0)
    clean = (0.002 + 0.0005 * rng.standard_normal((300, 300))).astype(np.float32)
    stars = rng.integers(0, 300, size=(900, 2))
    clean[stars[:, 0], stars[:, 1]] = rng.uniform(0.5, 1.0, size=900).astype(np.float32)

    with_outlier = clean.copy()
    with_outlier[0, 0] = -0.2  # negative border / calibration pixel

    ref = _astro_array_to_uint8_rgb(clean)
    out = _astro_array_to_uint8_rgb(with_outlier)
    assert out.shape == (300, 300, 3)
    # Same MTF-stretched background as without the outlier (was skipped before the fix).
    assert abs(float(np.median(out)) - float(np.median(ref))) <= 3
    assert 15 < float(np.median(out)) < 80


def _skyshot_wcs_header() -> str:
    hdr = fits.Header()
    hdr["CTYPE1"] = "RA---TAN"
    hdr["CTYPE2"] = "DEC--TAN"
    hdr["CRVAL1"] = 10.6847
    hdr["CRVAL2"] = 41.2687
    hdr["CRPIX1"] = 300.5
    hdr["CRPIX2"] = 200.5
    hdr["CD1_1"] = -0.0015
    hdr["CD1_2"] = 0.0002
    hdr["CD2_1"] = 0.0002
    hdr["CD2_2"] = 0.0015
    return hdr.tostring()


@pytest.mark.parametrize("ext", [".jpg", ".fits", ".webp"])
def test_skyshot_cli_solver_hinted_then_blind_pass_and_row_order(tmp_path, monkeypatch, ext):
    import asyncio
    import json
    import subprocess
    import backend.plate_solver as ps_mod
    from backend.plate_solver import SkyshotCliSolver

    fake_exe = tmp_path / "skyshot"
    fake_exe.write_bytes(b"#!")
    bundle_dir = tmp_path / "skyshot-full-2026.10.17.2"
    index_dir = bundle_dir / "index"  # layout written by tools/fetch_data.py
    index_dir.mkdir(parents=True)
    (index_dir / "manifest.json").write_text("{}")

    photo_dir = tmp_path / "user_photos"
    photo_dir.mkdir()
    img_path = photo_dir / f"M31_cropped{ext}"
    if ext == ".fits":
        fits.PrimaryHDU(np.zeros((400, 600), dtype=np.float32)).writeto(img_path)
    else:
        Image.new("RGB", (600, 400), color=(20, 30, 50)).save(img_path)

    wcs_text = _skyshot_wcs_header()
    recorded_cmds = []

    def fake_subprocess_run(cmd, **kwargs):
        recorded_cmds.append(list(cmd))
        assert cmd[:2] == [str(fake_exe), "solve"]
        assert cmd[cmd.index("--index") + 1] == str(index_dir)
        # Skyshot reads FITS/PNG/JPEG/TIFF natively; anything else is staged as PNG
        assert os.path.splitext(cmd[2])[1] == (".png" if ext == ".webp" else ext)
        if "--min-fov" in cmd:
            out = {"schema_version": 1, "solution": {"status": "unsolved", "reason": "No verified hypothesis"}}
            return subprocess.CompletedProcess(cmd, 1, json.dumps(out), "")
        with open(cmd[cmd.index("--wcs") + 1], "w", encoding="ascii") as f:
            f.write(wcs_text)
        out = {"schema_version": 1, "solution": {"status": "solved", "width": 600, "height": 400}}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(out), "")

    monkeypatch.setattr(ps_mod.subprocess, "run", fake_subprocess_run)

    settings = {
        "plate_solver": {
            "skyshot_path": str(fake_exe),
            "skyshot_index_path": str(bundle_dir),
            "timeout_sec": 30,
        },
        "telescope": {"focal_length": 400.0},
        "camera": {"sensor_width": 23.5, "sensor_height": 15.6},
    }
    solver = SkyshotCliSolver()
    assert solver.get_status(settings)["available"] is True

    solved = asyncio.run(
        solver.solve_file(filepath=str(img_path), width_px=600, height_px=400, settings=settings)
    )

    # Pass 1 narrows the FOV from the rig hint; pass 2 is a fully blind retry
    assert len(recorded_cmds) == 2
    lo = float(recorded_cmds[0][recorded_cmds[0].index("--min-fov") + 1])
    hi = float(recorded_cmds[0][recorded_cmds[0].index("--max-fov") + 1])
    assert lo < 3.36 < hi  # 23.5 mm sensor at 400 mm ~ 3.36 deg long side
    assert "--min-fov" not in recorded_cmds[1]

    assert solved["meta_source"] == "skyshot_solved"
    assert solved["is_plate_solved"] is True
    assert abs(solved["fov_w"] - 0.9) < 0.02
    assert abs(solved["fov_h"] - 0.6) < 0.02

    # Skyshot measures y along file row order: bottom-up for FITS, top-down for rasters
    # (same convention as Astrometry.net on a JPEG).
    marker = "" if ext == ".fits" else "COMMENT Astrometry.net".ljust(80)
    reference = SidecarWcsExtractor.parse_wcs_bytes(
        (marker + wcs_text).encode("ascii"), 600, 400
    )
    assert abs(solved["rotation_deg"] - reference["rotation_deg"]) < 1e-6
    assert solved["flip_x"] == reference["flip_x"]

    assert os.listdir(photo_dir) == [img_path.name]


def test_skyshot_cli_solver_requires_index_and_reports_cli_errors(tmp_path, monkeypatch):
    import asyncio
    import subprocess
    import backend.plate_solver as ps_mod
    from backend.plate_solver import SkyshotCliSolver

    fake_exe = tmp_path / "skyshot"
    fake_exe.write_bytes(b"#!")
    img_path = tmp_path / "frame.png"
    Image.new("RGB", (64, 48)).save(img_path)

    solver = SkyshotCliSolver()
    no_index = {"plate_solver": {"skyshot_path": str(fake_exe)}}
    assert solver.get_status(no_index)["available"] is False
    with pytest.raises(ValueError, match="index"):
        asyncio.run(solver.solve_file(str(img_path), 64, 48, settings=no_index))

    empty_index = {
        "plate_solver": {"skyshot_path": str(fake_exe), "skyshot_index_path": str(tmp_path)}
    }
    assert solver.get_status(empty_index)["available"] is False  # no manifest.json

    (tmp_path / "manifest.json").write_text("{}")
    settings = empty_index
    monkeypatch.setattr(
        ps_mod.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 2, "", "Error: bad index manifest\n"),
    )
    with pytest.raises(ValueError, match="bad index manifest"):
        asyncio.run(solver.solve_file(str(img_path), 64, 48, settings=settings))


def test_skyshot_index_resolution_layouts_and_env(tmp_path, monkeypatch):
    from backend.plate_solver import SkyshotCliSolver

    volume = tmp_path / "skyshot-index"
    for name in ("skyshot-full-2026.09.01.1", "skyshot-full-2026.10.17.2"):
        (volume / name / "index").mkdir(parents=True)
        (volume / name / "index" / "manifest.json").write_text("{}")
    (volume / ".cache").mkdir()
    newest = str(volume / "skyshot-full-2026.10.17.2" / "index")

    resolve = SkyshotCliSolver.resolve_index
    # Volume of bundles -> newest bundle; bundle root -> its index/; index itself -> as is
    assert resolve({"plate_solver": {"skyshot_index_path": str(volume)}}) == newest
    assert resolve({"plate_solver": {"skyshot_index_path": os.path.dirname(newest)}}) == newest
    assert resolve({"plate_solver": {"skyshot_index_path": newest}}) == newest

    # Operator-set env var is the fallback when settings leave the path blank
    monkeypatch.setenv("MSO_SKYSHOT_INDEX", str(volume))
    assert resolve({"plate_solver": {}}) == newest
    monkeypatch.setenv("MSO_SKYSHOT_INDEX", str(tmp_path / "missing"))
    assert resolve({}) is None
    monkeypatch.delenv("MSO_SKYSHOT_INDEX")
    assert resolve({}) is None


def test_removed_override_hides_image_but_keeps_file(tmp_path):
    folder = tmp_path / "photos"
    folder.mkdir()
    Image.new("RGB", (64, 48), (10, 20, 30)).save(folder / "m42.png")
    mgr = UserImageManager(
        cache_dir=str(tmp_path / "cache"),
        overrides_file=str(tmp_path / "overrides.json"),
    )
    item = mgr.scan_folder(str(folder), {}, True)["images"][0]
    assert not item.get("removed")

    mgr.save_override(item["override_key"], {"removed": True})
    again = mgr.scan_folder(str(folder), {}, False)["images"][0]
    assert again["removed"] is True
    assert (folder / "m42.png").is_file()

    mgr.save_override(item["override_key"], {"removed": False})
    assert not mgr.scan_folder(str(folder), {}, False)["images"][0].get("removed")


def _fake_skyshot_checkout(root):
    """Minimal skyshot-solver layout: binary, tools/fetch_data.py and a release catalogue.

    The stand-in downloader writes the archive into --cache and installs an index into
    --dest the way the real one does, so the whole flow runs without the network."""
    import json

    (root / "target" / "release").mkdir(parents=True)
    exe = root / "target" / "release" / "skyshot"
    exe.write_bytes(b"#!")
    (root / "tools").mkdir()
    (root / "tools" / "fetch_data.py").write_text(
        "import argparse, os, sys\n"
        "p = argparse.ArgumentParser()\n"
        "for a in ('--release', '--preset', '--cache', '--dest'): p.add_argument(a)\n"
        "a = p.parse_args()\n"
        "if os.environ.get('FAKE_FETCH_FAIL'):\n"
        "    sys.exit('fetch_data: download SHA256 mismatch')\n"
        "with open(os.path.join(a.cache, 'idx.tar.gz'), 'wb') as f: f.write(b'x' * 10)\n"
        "os.makedirs(os.path.join(a.dest, 'index'))\n"
        "open(os.path.join(a.dest, 'index', 'manifest.json'), 'w').write('{}')\n"
        "print('Installed idx')\n"
    )
    rel = root / "provenance" / "data-releases" / "2026.10.17.2"
    rel.mkdir(parents=True)
    (rel / "release.json").write_text(json.dumps({
        "artifacts": [{"bundle_id": "idx", "archive": "idx.tar.gz", "bytes": 10}],
        "presets": {"full": {"index": "idx"}},
    }))
    return exe


def _wait_for_download(downloader, settings, exe, timeout=20):
    import time as _time

    deadline = _time.time() + timeout
    while _time.time() < deadline:
        st = downloader.get_status(settings, index_found=False, skyshot_exe=str(exe))
        if st["state"] != "running":
            return st
        _time.sleep(0.05)
    raise AssertionError("download did not finish")


def test_skyshot_index_download_installs_into_configured_folder(tmp_path, monkeypatch):
    from backend.plate_solver import SkyshotCliSolver
    from backend.skyshot_index_download import SkyshotIndexDownloader

    monkeypatch.delenv("MSO_SKYSHOT_INDEX", raising=False)
    exe = _fake_skyshot_checkout(tmp_path / "skyshot-solver")
    index_root = tmp_path / "index-root"
    settings = {"plate_solver": {"skyshot_path": str(exe), "skyshot_index_path": str(index_root)}}

    dl = SkyshotIndexDownloader()
    st = dl.get_status(settings, index_found=False, skyshot_exe=str(exe))
    assert st["can_download"] is True and st["download_size_bytes"] == 10

    # A failed earlier install leaves .incomplete; it must be ignored and replaced.
    stale = index_root / "skyshot-full-2026.10.17.2"
    (stale / "index").mkdir(parents=True)
    (stale / "index" / "manifest.json").write_text("{}")
    (stale / ".incomplete").write_text("")
    assert SkyshotCliSolver.resolve_index(settings) is None

    dl.start(settings, index_found=False, skyshot_exe=str(exe))
    st = _wait_for_download(dl, settings, exe)
    assert st["state"] == "done", st
    assert SkyshotCliSolver.resolve_index(settings) == str(stale / "index")
    assert not (index_root / ".download-cache").exists()  # archive cleaned up

    with pytest.raises(ValueError, match="already installed"):
        dl.start(settings, index_found=True, skyshot_exe=str(exe))


def test_skyshot_index_download_reports_failures_and_missing_tools(tmp_path, monkeypatch):
    from backend.skyshot_index_download import SkyshotIndexDownloader

    monkeypatch.delenv("MSO_SKYSHOT_INDEX", raising=False)
    dl = SkyshotIndexDownloader()
    lone_exe = tmp_path / "bin" / "skyshot"
    lone_exe.parent.mkdir()
    lone_exe.write_bytes(b"#!")
    no_tools = {"plate_solver": {"skyshot_path": str(lone_exe)}}
    st = dl.get_status(no_tools, index_found=False, skyshot_exe=str(lone_exe))
    assert st["can_download"] is False and "fetch_data.py" in st["unavailable_reason"]
    with pytest.raises(ValueError, match="fetch_data.py"):
        dl.start(no_tools, index_found=False, skyshot_exe=str(lone_exe))

    exe = _fake_skyshot_checkout(tmp_path / "skyshot-solver")
    settings = {"plate_solver": {"skyshot_path": str(tmp_path / "skyshot-solver"),
                                 "skyshot_index_path": str(tmp_path / "idx")}}
    monkeypatch.setenv("FAKE_FETCH_FAIL", "1")
    dl.start(settings, index_found=False, skyshot_exe=str(exe))
    st = _wait_for_download(dl, settings, exe)
    assert st["state"] == "error"
    assert "SHA256 mismatch" in st["message"]


def test_user_images_folder_falls_back_to_operator_env(tmp_path, monkeypatch):
    from backend.config import get_user_images_folder

    folder = tmp_path / "mounted"
    folder.mkdir()
    Image.new("RGB", (64, 48), (10, 20, 30)).save(folder / "m31.png")

    monkeypatch.delenv("MSO_USER_IMAGES_DIR", raising=False)
    assert get_user_images_folder({"user_images_folder": ""}) == ""
    monkeypatch.setenv("MSO_USER_IMAGES_DIR", str(folder))
    assert get_user_images_folder({}) == str(folder)
    # An explicitly saved folder still wins over the env default
    assert get_user_images_folder({"user_images_folder": "/elsewhere"}) == "/elsewhere"

    monkeypatch.setattr(main_mod, "load_settings", lambda: {"user_images_folder": ""})
    with TestClient(main_mod.app) as client:
        body = client.get("/api/user-images").json()
    assert body["folder"] == str(folder)
    assert [img["filename"] for img in body["images"]] == ["m31.png"]


def test_scan_progress_and_header_only_fits_rescan(tmp_path, monkeypatch):
    folder = tmp_path / "photos"
    folder.mkdir()
    Image.new("RGB", (64, 48)).save(folder / "a.png")
    fits.PrimaryHDU(np.random.rand(30, 40).astype(np.float32)).writeto(folder / "b.fits")
    mgr = UserImageManager(
        cache_dir=str(tmp_path / "cache"), overrides_file=str(tmp_path / "ov.json")
    )
    assert mgr.get_scan_progress()["active"] is False

    seen = []
    real_inspect = mgr._inspect_and_prepare_file

    def spy(**kw):
        seen.append(mgr.get_scan_progress())
        return real_inspect(**kw)

    monkeypatch.setattr(mgr, "_inspect_and_prepare_file", spy)
    images = mgr.scan_folder(str(folder), {}, True)["images"]
    assert [p["current"] for p in seen] == [1, 2]
    assert all(p["active"] and p["total"] == 2 for p in seen)
    assert mgr.get_scan_progress() == {"active": False, "current": 2, "total": 2}
    fits_item = next(i for i in images if i["filename"] == "b.fits")
    assert (fits_item["width_px"], fits_item["height_px"]) == (40, 30)

    # Rescan with the preview already on disk must not read the FITS pixel data.
    from astropy.io.fits.hdu.image import _ImageBaseHDU

    def no_data(self):
        raise AssertionError("pixel data read although preview is cached")

    monkeypatch.setattr(_ImageBaseHDU, "data", property(no_data))
    again = mgr.scan_folder(str(folder), {}, True)["images"]
    fits_again = next(i for i in again if i["filename"] == "b.fits")
    assert (fits_again["width_px"], fits_again["height_px"]) == (40, 30)
