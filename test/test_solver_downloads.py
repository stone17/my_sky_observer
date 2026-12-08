"""In-app solver installs: the ASTAP CLI + star database download, the Skyshot build
bundled into the desktop app, and the embedded interpreter that runs Skyshot's
index downloader inside a packaged app."""
import asyncio
import hashlib
import io
import os
import subprocess
import sys
import time
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import backend.astap_download as astap_mod
import backend.main as main_mod
import backend.plate_solver as ps_mod
import backend.skyshot_index_download as sky_dl
from backend.embedded_python import RUN_SCRIPT_FLAG, run_script

# --- embedded interpreter ------------------------------------------------------------


def test_run_script_behaves_like_python_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    monkeypatch.setattr(sys, "path", list(sys.path))
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "helper_mod_xyz.py").write_text("VALUE = 'sibling import ok'\n")
    (tools / "main_script.py").write_text(
        "import sys\n"
        "from helper_mod_xyz import VALUE\n"
        "print(VALUE, sys.argv[1:])\n"
        "if '--fail' in sys.argv:\n"
        "    sys.exit('fetch_data: boom')\n"
        "if '--code' in sys.argv:\n"
        "    sys.exit(3)\n"
    )
    script = str(tools / "main_script.py")

    assert run_script([script, "--dest", "x"]) == 0
    assert "sibling import ok ['--dest', 'x']" in capsys.readouterr().out
    assert run_script([script, "--code"]) == 3
    assert run_script([script, "--fail"]) == 1
    assert "fetch_data: boom" in capsys.readouterr().err
    assert run_script([str(tmp_path / "missing.py")]) == 2
    assert run_script([]) == 2


def test_run_py_dispatches_script_flag_before_starting_the_app(tmp_path):
    script = tmp_path / "hello.py"
    script.write_text("import sys; print('ran', sys.argv[1:]); sys.exit(7)\n")
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    # A stand-in "webview" module that fails on import proves the GUI never loads.
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "webview.py").write_text("raise SystemExit('GUI imported')\n")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(stubs), repo]))
    proc = subprocess.run(
        [sys.executable, os.path.join(repo, "run.py"), RUN_SCRIPT_FLAG, str(script), "--a"],
        capture_output=True, text=True, env=env, cwd=repo, timeout=60,
    )
    assert proc.returncode == 7, proc.stderr
    assert "ran ['--a']" in proc.stdout


def test_frozen_app_runs_skyshot_downloader_with_its_own_python(monkeypatch):
    monkeypatch.setattr(sky_dl, "IS_FROZEN", True)
    assert sky_dl.python_command() == [sys.executable, RUN_SCRIPT_FLAG]
    monkeypatch.setattr(sky_dl, "IS_FROZEN", False)
    assert sky_dl.python_command() == [sys.executable, "-E", "-s"]


# --- Skyshot bundled into the desktop app --------------------------------------------


def _bundled_skyshot(root):
    """vendor/skyshot as build_exe.py stages it: binary, tools/, provenance/."""
    import json

    bundle = root / "vendor" / "skyshot"
    (bundle / "tools").mkdir(parents=True)
    exe = bundle / ("skyshot.exe" if sys.platform == "win32" else "skyshot")
    exe.write_bytes(b"#!")
    (bundle / "tools" / "fetch_data.py").write_text("print('fake')\n")
    rel = bundle / "provenance" / "data-releases" / "2026.10.17.2"
    rel.mkdir(parents=True)
    (rel / "release.json").write_text(json.dumps({
        "artifacts": [{"bundle_id": "idx", "archive": "idx.tar.gz", "bytes": 10}],
        "presets": {"full": {"index": "idx"}},
    }))
    return bundle, exe


def test_bundled_skyshot_is_found_and_its_downloader_used(tmp_path, monkeypatch):
    bundle, exe = _bundled_skyshot(tmp_path)
    monkeypatch.setattr(ps_mod, "BUNDLED_SKYSHOT_DIR", str(bundle))
    monkeypatch.setattr(sky_dl, "BUNDLED_SKYSHOT_DIR", str(bundle))
    monkeypatch.delenv("MSO_SKYSHOT_TOOLS", raising=False)
    monkeypatch.setattr(sky_dl, "DOCKER_TOOLS_DIR", str(tmp_path / "no-docker"))

    resolved = ps_mod.SkyshotCliSolver.resolve_executable({})
    assert resolved == str(exe)

    script = sky_dl.find_fetch_script({}, None)
    assert script == str(bundle / "tools" / "fetch_data.py")
    assert sky_dl.find_release(script).endswith(os.path.join("2026.10.17.2", "release.json"))

    # An explicitly configured Skyshot still wins over the bundled one.
    own = tmp_path / "own" / "skyshot"
    own.parent.mkdir()
    own.write_bytes(b"#!")
    assert ps_mod.SkyshotCliSolver.resolve_executable(
        {"plate_solver": {"skyshot_path": str(own)}}
    ) == str(own)


# --- ASTAP: locating the CLI and its star database -----------------------------------


@pytest.mark.parametrize(
    "system,machine,expected",
    [
        ("win32", "AMD64", "windows-x64"),
        ("win32", "ARM64", "windows-x64"),
        ("darwin", "arm64", "macos-arm64"),
        ("darwin", "x86_64", "macos-x64"),
        ("linux", "x86_64", "linux-x64"),
        ("linux", "aarch64", "linux-arm64"),
        ("linux", "armv7l", "linux-armhf"),
        ("linux", "riscv64", None),
        ("freebsd14", "amd64", None),
    ],
)
def test_astap_platform_key(system, machine, expected):
    key = astap_mod.platform_key(system, machine)
    assert key == expected
    if key:
        assert key in astap_mod.ASTAP_CLI_PINS


def test_astap_pins_are_well_formed():
    for pin in [*astap_mod.ASTAP_CLI_PINS.values(), astap_mod.ASTAP_DATABASE_PIN]:
        assert len(pin["sha256"]) == 64 and int(pin["sha256"], 16) >= 0
        assert pin["bytes"] > 0 and not pin["path"].startswith("/")


def test_astap_uses_managed_install_and_passes_its_database(tmp_path, monkeypatch):
    managed = tmp_path / "astap"
    managed.mkdir()
    monkeypatch.setattr(ps_mod, "MANAGED_ASTAP_DIR", str(managed))
    monkeypatch.setattr(ps_mod.shutil, "which", lambda _cmd: None)

    exe = managed / "astap_cli"
    exe.write_bytes(b"#!")
    assert ps_mod.AstapCliSolver.resolve_executable({}) == str(exe)
    assert ps_mod.AstapCliSolver().get_status({})["database_path"] == ""
    (managed / "d50_0101.1476").write_bytes(b"\0")
    assert astap_mod.find_star_database_dir(str(exe)) == str(managed)
    assert ps_mod.AstapCliSolver().get_status({})["database_path"] == str(managed)

    img = tmp_path / "m31.png"
    Image.new("RGB", (60, 40)).save(img)
    recorded = []

    def fake_run(cmd, **kwargs):
        recorded.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(ps_mod.subprocess, "run", fake_run)
    with pytest.raises(ValueError, match="could not plate-solve"):
        asyncio.run(ps_mod.AstapCliSolver().solve_file(str(img), 60, 40, settings={}))
    assert recorded and all(cmd[cmd.index("-d") + 1] == str(managed) for cmd in recorded)


# --- ASTAP: the download itself ------------------------------------------------------


def _zip_bytes(members: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _pin(path, data):
    return {"path": path, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


@pytest.fixture
def fake_sourceforge(tmp_path, monkeypatch):
    """Point the ASTAP downloader at a temp install dir and an in-memory SourceForge."""
    managed = tmp_path / "astap"
    monkeypatch.setattr(astap_mod, "MANAGED_ASTAP_DIR", str(managed))
    monkeypatch.setattr(ps_mod, "MANAGED_ASTAP_DIR", str(managed))
    monkeypatch.setattr(astap_mod, "platform_key", lambda *a: "linux-x64")
    monkeypatch.setattr(astap_mod, "_cli_name", lambda: "astap_cli")

    cli_zip = _zip_bytes({"astap_cli": b"ELF-astap"})
    db_zip = _zip_bytes({
        "d50_0101.1476": b"a" * 3000,
        "sub/d50_0201.1476": b"b" * 3000,
        "../evil.1476": b"x",            # not a database name -> ignored
        "../../d50_0301.1476": b"c",     # folder prefix dropped -> stays inside
        "readme.txt": b"hi",
    })
    files = {
        "linux_installer/cli.zip": cli_zip,
        "star_databases/db.zip": db_zip,
    }
    monkeypatch.setattr(astap_mod, "ASTAP_CLI_PINS", {"linux-x64": _pin("linux_installer/cli.zip", cli_zip)})
    monkeypatch.setattr(astap_mod, "ASTAP_DATABASE_PIN", _pin("star_databases/db.zip", db_zip))

    state = {"requests": [], "fail_after": None, "served": dict(files)}

    def handler(request: httpx.Request):
        path = request.url.path.split("/project/astap-program/", 1)[1]
        state["requests"].append((path, request.headers.get("Range")))
        body = state["served"].get(path)
        if body is None:
            return httpx.Response(404)
        rng = request.headers.get("Range")
        if rng:
            start = int(rng.split("=")[1].rstrip("-"))
            return httpx.Response(206, content=body[start:])
        if state["fail_after"] is not None and path.endswith("db.zip"):
            # Connection drops part-way through the big file.
            return httpx.Response(200, content=body[: state["fail_after"]])
        return httpx.Response(200, content=body)

    real_client = httpx.Client

    def client_factory(**kwargs):
        kwargs.pop("transport", None)
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(astap_mod.httpx, "Client", client_factory)
    return managed, state


def _wait(dl, exe=None, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = dl.get_status(exe)
        if st["state"] != "running":
            return st
        time.sleep(0.02)
    raise AssertionError("ASTAP download did not finish")


def test_astap_download_installs_cli_and_database(fake_sourceforge):
    managed, state = fake_sourceforge
    dl = astap_mod.AstapDownloader()
    st = dl.get_status(None)
    assert st["can_download"] and not st["installed"]
    assert st["download_size_bytes"] == (
        astap_mod.ASTAP_DATABASE_PIN["bytes"] + astap_mod.ASTAP_CLI_PINS["linux-x64"]["bytes"]
    )

    dl.start(None)
    st = _wait(dl)
    assert st["state"] == "done", st

    exe = managed / "astap_cli"
    assert exe.read_bytes() == b"ELF-astap"
    if sys.platform != "win32":
        assert os.access(exe, os.X_OK)
    assert sorted(p.name for p in managed.iterdir()) == [
        "astap_cli", "d50_0101.1476", "d50_0201.1476", "d50_0301.1476",
    ]
    assert not (managed.parent / "evil.1476").exists()
    assert not (managed / astap_mod.DOWNLOAD_DIRNAME).exists()  # archives cleaned up

    st = dl.get_status(str(exe))
    assert st["installed"] and not st["can_download"]
    with pytest.raises(ValueError, match="already installed"):
        dl.start(str(exe))


def test_astap_download_resumes_after_a_dropped_connection(fake_sourceforge):
    managed, state = fake_sourceforge
    dl = astap_mod.AstapDownloader()
    state["fail_after"] = 500
    dl.start(None)
    st = _wait(dl)
    assert st["state"] == "error" and "incomplete" in st["message"]
    assert not (managed / "astap_cli").exists()  # CLI only lands after the database

    state["fail_after"] = None
    dl.start(None)
    st = _wait(dl)
    assert st["state"] == "done", st
    assert ("star_databases/db.zip", "bytes=500-") in state["requests"]


def test_astap_download_rejects_checksum_mismatch(fake_sourceforge):
    managed, state = fake_sourceforge
    state["served"]["star_databases/db.zip"] = b"Z" * astap_mod.ASTAP_DATABASE_PIN["bytes"]
    dl = astap_mod.AstapDownloader()
    dl.start(None)
    st = _wait(dl)
    assert st["state"] == "error" and "pinned checksum" in st["message"]
    assert not any(p.suffix == ".1476" for p in managed.iterdir())
    # The bad file is discarded, so a retry downloads it again from scratch.
    assert not any((managed / astap_mod.DOWNLOAD_DIRNAME).glob("db.zip*"))


def test_astap_download_unsupported_platform(monkeypatch):
    monkeypatch.setattr(astap_mod, "platform_key", lambda *a: None)
    dl = astap_mod.AstapDownloader()
    st = dl.get_status(None)
    assert not st["can_download"] and "No ASTAP command-line build" in st["unavailable_reason"]
    with pytest.raises(ValueError, match="No ASTAP command-line build"):
        dl.start(None)


def test_astap_download_api(fake_sourceforge, monkeypatch):
    managed, _ = fake_sourceforge
    fresh = astap_mod.AstapDownloader()
    monkeypatch.setattr(main_mod, "astap_downloader", fresh)
    monkeypatch.setattr(ps_mod.shutil, "which", lambda _cmd: None)
    monkeypatch.setattr(ps_mod.AstapCliSolver, "resolve_executable",
                        staticmethod(lambda settings=None: str(managed / "astap_cli")
                                     if (managed / "astap_cli").exists() else None))
    with TestClient(main_mod.app) as client:
        st = client.get("/api/user-images/astap").json()
        assert st["can_download"] is True and st["database"] == "D50"
        res = client.post("/api/user-images/astap/download")
        assert res.status_code == 200
        _wait(fresh)
        st = client.get("/api/user-images/astap").json()
        assert st["installed"] is True
        assert client.post("/api/user-images/astap/download").status_code == 400
        assert client.post("/api/user-images/astap/cancel").status_code == 200


# --- no console window flashes on Windows --------------------------------------------


def test_no_console_window_kwargs_only_on_windows(monkeypatch):
    import backend.config as cfg_mod

    monkeypatch.setattr(cfg_mod.sys, "platform", "win32")
    assert cfg_mod.no_console_window_kwargs() == {"creationflags": 0x08000000}
    monkeypatch.setattr(cfg_mod.sys, "platform", "linux")
    assert cfg_mod.no_console_window_kwargs() == {}


@pytest.mark.parametrize("solver_name", ["astap", "skyshot"])
def test_solvers_launch_without_a_console_window(tmp_path, monkeypatch, solver_name):
    marker = {"creationflags": 0x08000000}
    monkeypatch.setattr(ps_mod, "no_console_window_kwargs", lambda: dict(marker))
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append(kwargs.get("creationflags"))
        return subprocess.CompletedProcess(cmd, 1, "", "")

    monkeypatch.setattr(ps_mod.subprocess, "run", fake_run)
    exe = tmp_path / "solver-bin"
    exe.write_bytes(b"#!")
    img = tmp_path / "m31.png"
    Image.new("RGB", (60, 40)).save(img)
    if solver_name == "astap":
        solver, settings = ps_mod.AstapCliSolver(), {"plate_solver": {"astap_path": str(exe)}}
    else:
        index = tmp_path / "index"
        index.mkdir()
        (index / "manifest.json").write_text("{}")
        solver = ps_mod.SkyshotCliSolver()
        settings = {"plate_solver": {"skyshot_path": str(exe), "skyshot_index_path": str(index)}}
    with pytest.raises(ValueError):
        asyncio.run(solver.solve_file(str(img), 60, 40, settings=settings))
    assert seen and all(flag == 0x08000000 for flag in seen)
