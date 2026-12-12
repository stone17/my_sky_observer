# My Sky Observer

Fast, dark-mode astrophotography target planner, FOV framing assistant, and interactive sky atlas.

[![Buy Me A Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-ffdd00?style=for-the-badge&logo=buy-me-a-coffee&logoColor=black)](https://buymeacoffee.com/mxpwr)

![Target View](docs/targetview.png)
![Sky View](docs/skyview.png)

> **Core Workflow:** Set your location, equipment, and filters, then click **⬇️ Download Filtered** to pre-cache high-res cutouts for all matching targets — enabling instant, zero-lag browsing (online or in the field).

## Features

- **Target Planning:** Filter thousands of deduplicated catalog DSOs, planets, and comets by altitude, night visibility hours, magnitude, size, type, and favorites.
- **Night & Ephemeris Console:** Inspect altitude curves, moon illumination/separation, twilight bounds, and custom observing dates or time windows.
- **Sensor Framing:** Project primary and comparison telescope/camera FOVs with rotation onto cached high-resolution DSS/SDSS cutouts.
- **60 FPS Sky Map:** Zoom seamlessly from target framing out to an interactive wide-field sky atlas with constellations, horizon rings, and bundled multi-LOD WebP survey tiles.
- **Your Own Photos on the Sky Map:** Load a folder of your astrophotos and overlay them on the sky. Photos with WCS / AVM / FITS metadata place themselves; others can be plate-solved with [Skyshot](https://github.com/ashtree74/skyshot-solver), ASTAP or Astrometry.net, or aligned by hand.
- **N.I.N.A. Sync:** Push target coordinates and framing rotation directly to N.I.N.A. (native or via Docker).
- **Offline Ready:** Bundled sky atlas plus persistent local cache for pre-downloaded cutouts, settings, and favorites.

## Bring Your Own Astrophotos

Overlay your own astrophotos on the Sky Map, at their true position, scale and rotation. They sit among the catalog targets, so you can see what you've already captured and what's still waiting nearby.

![Your own photos overlaid on the Sky Map](docs/user_images.png)

- **Add a folder:** Point the **📷 Photos** page (left rail) at a folder of JPEG, PNG, WebP, TIFF or FITS images.
- **Automatic placement:** Photos that carry WCS / AVM / FITS metadata appear on the sky right away.
- **Plate solve the rest:** Solve any photo with one click using Skyshot, ASTAP or Astrometry.net (see [Plate Solving Your Own Photos](#plate-solving-your-own-photos)), or align it by hand with **Align**.
- **Toggle anytime:** Turn the overlay on or off with **My Photos** in the Sky Map toolbar. In Target View, your photos cross-fade over the survey cutout.

## Quick Start

### Windows Binary (Recommended)

Download and run the latest standalone Windows release from **[GitHub Releases](https://github.com/stone17/my_sky_observer/releases)** — no Python, Node.js, or Docker required.

### Docker

```bash
docker-compose up -d --build
```
Open `http://localhost:8000`.

### From Source (Python 3.10+ & Node.js)

**Windows:**
```bat
install.bat
```

**Linux / macOS:**
```bash
./install.sh
uvicorn backend.main:app --reload
```

- **Web UI:** `uvicorn backend.main:app --reload` (`http://127.0.0.1:8000`)
- **Desktop Window:** `python run.py`
- **Dev & Tests:** `cd frontend && npm run dev` · `pytest`

### Plate Solving Your Own Photos

The **📷 Photos** page (left rail) supports three plate solvers:

- **[Skyshot](https://github.com/ashtree74/skyshot-solver)** (offline): blind-solves in milliseconds without any position or scale hints.
- **[ASTAP](https://www.hnsky.org/astap.htm)** (offline): fast, reliable solving of stacks and FITS files.
- **[Astrometry.net](https://nova.astrometry.net)** (online): blind-solves heavily edited or cropped JPEGs. Needs a free API key.

Its **Plate Solving** section can install both offline solvers for you:

- **⬇ Download ASTAP**: the ASTAP command-line solver and its D50 star database (~900 MB) from SourceForge. Each file is checked against a pinned SHA-256 and installed into the app's data folder. When ASTAP publishes a new build, the old pins stop matching and the download fails safely; refresh them with `python scripts/update_astap_pins.py` (add `--database` to re-pin D50 as well).
- **⬇ Download Skyshot Index**: Skyshot's ~840 MB index. The Windows binary and Docker image already include the Skyshot solver itself.

### Building the Desktop Executable

```bash
pip install -r requirements-desktop.txt pyinstaller
python build_exe.py          # --console keeps a console window, --no-skyshot skips Skyshot
```

`build_exe.py` builds Skyshot from the same pinned commit as the Dockerfile and bundles it into the exe, so users need nothing extra. This step needs Rust ([rustup.rs](https://rustup.rs)) and Python 3.11.4 or newer. Without `cargo`, the exe is built without Skyshot and a warning is printed. The bundled Skyshot downloads its index using the exe's own Python, so users don't need Python installed.

## Credits

My Sky Observer builds on the work of these projects. Thank you!

- **[Skyshot](https://github.com/ashtree74/skyshot-solver)** by ashtree74: the fast offline blind plate solver bundled with the Windows binary and Docker image.
- **[ASTAP](https://www.hnsky.org/astap.htm)** by Han Kleijn: offline plate solver and star databases.
- **[Astrometry.net](https://astrometry.net)**: online blind plate solving via nova.astrometry.net.
- **Digitized Sky Survey** (STScI / Caltech / UKST / AAO) via **NASA HEASARC [SkyView](https://skyview.gsfc.nasa.gov)**: survey imagery for the sky atlas and target cutouts.
- **[N.I.N.A.](https://nighttime-imaging.eu)**: the imaging suite targets and framing can be sent to.

## License

- **Code:** [MIT License](LICENSE)
- **Bundled Sky Atlas (`frontend/public/sky_atlas/`):** [CC BY-NC-SA 4.0](LICENSE-ASSETS.md) — Digitized Sky Survey (STScI / Caltech / UKST / AAO / NASA HEASARC *SkyView*).
- **Skyshot solver (bundled in the Windows binary and Docker image):** Apache-2.0 ([skyshot-solver](https://github.com/ashtree74/skyshot-solver)); its LICENSE, NOTICE and third-party notices ship alongside it. The Skyshot index data is for non-commercial use only.
- **ASTAP:** not bundled; it is downloaded from its official SourceForge project when you choose to install it.
