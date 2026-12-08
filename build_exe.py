import hashlib
import os
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import warnings
import subprocess
from concurrent.futures import ThreadPoolExecutor
import PyInstaller.__main__
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

# Increase recursion limit for complex library analysis
sys.setrecursionlimit(5000)

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
CUSTOM_HOOKS_DIR = os.path.join(REPO_ROOT, "build", "_pyi_hooks")
SKYSHOT_SRC_ROOT = os.path.join(REPO_ROOT, "build", "skyshot-src")
SKYSHOT_STAGE_DIR = os.path.join(REPO_ROOT, "build", "vendor", "skyshot")
# Where the app looks for it at runtime (backend.config.BUNDLED_TOOLS_DIR / "skyshot").
SKYSHOT_BUNDLE_DEST = "vendor/skyshot"

HOOK_ASTROPY_CONTENT = """import warnings
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

def _filter_astropy(name):
    excluded = (
        'astropy.samp',
        'astropy.visualization',
        'astropy.cosmology',
        'astropy.modeling',
        'astropy.nddata',
        'astropy.convolution',
        'astropy.stats',
        'astropy.timeseries',
    )
    return (
        not name.startswith(excluded)
        and '.tests' not in name
        and '.conftest' not in name
        and '.benchmarks' not in name
    )

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    datas = collect_data_files('astropy')
    for path, target in collect_data_files('astropy', include_py_files=True):
        if path.endswith(('_parsetab.py', '_lextab.py')):
            datas.append((path, target))
    datas += copy_metadata('astropy')
    datas += copy_metadata('numpy')
    hiddenimports = collect_submodules('astropy', filter=_filter_astropy)
    hiddenimports += ['numpy.lib.recfunctions']
"""

HOOK_NOOP_CONTENT = """# Override built-in hook to suppress missing optional hidden imports
hiddenimports = []
"""

def ensure_custom_hooks():
    os.makedirs(CUSTOM_HOOKS_DIR, exist_ok=True)
    with open(os.path.join(CUSTOM_HOOKS_DIR, "hook-astropy.py"), "w", encoding="utf-8") as f:
        f.write(HOOK_ASTROPY_CONTENT)
    with open(os.path.join(CUSTOM_HOOKS_DIR, "hook-pycparser.py"), "w", encoding="utf-8") as f:
        f.write(HOOK_NOOP_CONTENT)
    with open(os.path.join(CUSTOM_HOOKS_DIR, "hook-pandas.io.sql.py"), "w", encoding="utf-8") as f:
        f.write(HOOK_NOOP_CONTENT)

def build_frontend():
    print("Building Frontend...")
    frontend_dir = os.path.join(REPO_ROOT, 'frontend')
    # npm is a .cmd shim on Windows; resolve it instead of using shell=True with a list.
    npm = shutil.which('npm') or 'npm'
    if not os.path.exists(os.path.join(frontend_dir, 'node_modules')):
        subprocess.check_call([npm, 'ci', '--ignore-scripts'], cwd=frontend_dir)
    subprocess.check_call([npm, 'run', 'build'], cwd=frontend_dir)
    print("Frontend build complete.")

def _skyshot_pin():
    """Skyshot commit + tarball SHA-256, read from the Dockerfile so both builds stay
    on the same pinned version."""
    with open(os.path.join(REPO_ROOT, "Dockerfile"), "r", encoding="utf-8") as f:
        text = f.read()
    commit = re.search(r"^ARG SKYSHOT_COMMIT=([0-9a-f]{40})\s*$", text, re.M)
    sha256 = re.search(r"^ARG SKYSHOT_SHA256=([0-9a-f]{64})\s*$", text, re.M)
    if not commit or not sha256:
        raise RuntimeError("SKYSHOT_COMMIT / SKYSHOT_SHA256 not found in the Dockerfile")
    return commit.group(1), sha256.group(1)


def _fetch_skyshot_source(commit, sha256, src_dir):
    url = f"https://github.com/ashtree74/skyshot-solver/archive/{commit}.tar.gz"
    os.makedirs(SKYSHOT_SRC_ROOT, exist_ok=True)
    archive = os.path.join(SKYSHOT_SRC_ROOT, f"{commit}.tar.gz")
    print(f"Downloading Skyshot source {commit[:12]}...")
    with urllib.request.urlopen(url, timeout=120) as resp, open(archive, "wb") as out:
        shutil.copyfileobj(resp, out)
    digest = hashlib.sha256()
    with open(archive, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    if digest.hexdigest() != sha256:
        os.remove(archive)
        raise RuntimeError("Skyshot source archive does not match the pinned SHA-256")
    if not hasattr(tarfile, "data_filter"):
        raise RuntimeError("unpacking the Skyshot source safely needs Python 3.11.4 or newer")
    with tempfile.TemporaryDirectory(dir=SKYSHOT_SRC_ROOT) as tmp:
        with tarfile.open(archive) as tar:
            tar.extractall(tmp, filter="data")
        (top,) = os.listdir(tmp)  # GitHub archives hold one <repo>-<commit>/ folder
        shutil.rmtree(src_dir, ignore_errors=True)
        shutil.move(os.path.join(tmp, top), src_dir)
    os.remove(archive)


def build_skyshot():
    """Compile the pinned Skyshot plate solver and stage it with its index downloader.

    Returns (datas, binaries) for PyInstaller, or empty lists when Skyshot is skipped:
    with --no-skyshot, without a Rust toolchain (cargo), or when its build fails. The
    exe then works as before, minus the bundled Skyshot."""
    if '--no-skyshot' in sys.argv:
        print("Skipping Skyshot (--no-skyshot).")
        return [], []
    cargo = shutil.which('cargo')
    if not cargo:
        print(
            "WARNING: cargo (Rust) not found; building WITHOUT the Skyshot plate solver. "
            "Install Rust from https://rustup.rs to bundle it."
        )
        return [], []
    try:
        commit, sha256 = _skyshot_pin()
        src_dir = os.path.join(SKYSHOT_SRC_ROOT, commit)
        exe_name = 'skyshot.exe' if os.name == 'nt' else 'skyshot'
        built = os.path.join(src_dir, 'target', 'release', exe_name)
        if not os.path.isfile(built):
            if not os.path.isfile(os.path.join(src_dir, 'Cargo.toml')):
                _fetch_skyshot_source(commit, sha256, src_dir)
            print("Building Skyshot (cargo build --release --locked)...")
            subprocess.check_call([cargo, 'build', '--release', '--locked'], cwd=src_dir)

        # Stage only what the app needs: the binary, the stdlib-only downloader with its
        # sibling modules, the pinned release catalogue, and the licence files.
        shutil.rmtree(SKYSHOT_STAGE_DIR, ignore_errors=True)
        os.makedirs(os.path.join(SKYSHOT_STAGE_DIR, 'tools'))
        shutil.copy2(built, os.path.join(SKYSHOT_STAGE_DIR, exe_name))
        tools_src = os.path.join(src_dir, 'tools')
        for name in os.listdir(tools_src):
            if name.endswith('.py') and not name.startswith('test_'):
                shutil.copy2(os.path.join(tools_src, name), os.path.join(SKYSHOT_STAGE_DIR, 'tools', name))
        shutil.copytree(
            os.path.join(src_dir, 'provenance', 'data-releases'),
            os.path.join(SKYSHOT_STAGE_DIR, 'provenance', 'data-releases'),
        )
        for name in ('LICENSE', 'NOTICE', 'THIRD_PARTY_NOTICES.md'):
            if os.path.isfile(os.path.join(src_dir, name)):
                shutil.copy2(os.path.join(src_dir, name), os.path.join(SKYSHOT_STAGE_DIR, name))
    except Exception as e:
        print(f"WARNING: Skyshot build failed ({e}); building WITHOUT the Skyshot plate solver.")
        return [], []

    dest = SKYSHOT_BUNDLE_DEST
    datas = [
        (os.path.join(SKYSHOT_STAGE_DIR, 'tools'), f'{dest}/tools'),
        (os.path.join(SKYSHOT_STAGE_DIR, 'provenance'), f'{dest}/provenance'),
    ]
    for name in ('LICENSE', 'NOTICE', 'THIRD_PARTY_NOTICES.md'):
        path = os.path.join(SKYSHOT_STAGE_DIR, name)
        if os.path.isfile(path):
            datas.append((path, dest))
    # As a binary, so PyInstaller keeps it executable when the exe unpacks itself.
    binaries = [(os.path.join(SKYSHOT_STAGE_DIR, exe_name), dest)]
    print(f"Skyshot {commit[:12]} staged for bundling.")
    return datas, binaries


def collect_package_assets(pkg):
    pkg_datas = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            pkg_datas.extend(collect_data_files(pkg))
        except Exception as e:
            print(f"Warning: Could not collect data files for {pkg}: {e}")
        try:
            pkg_datas.extend(copy_metadata(pkg))
        except Exception:
            pass
    return pkg_datas

def prepare_pyinstaller_datas():
    ensure_custom_hooks()
    datas = [
        ('frontend/dist', 'frontend/dist'),
        ('catalogs', 'catalogs'),
        ('settings_default.yaml', '.'),
        ('components.yaml', '.')
    ]
    packages = ['astropy_iers_data', 'astroplan']
    with ThreadPoolExecutor(max_workers=len(packages)) as executor:
        for pkg_datas in executor.map(collect_package_assets, packages):
            datas.extend(pkg_datas)
    return datas

def build_exe(datas, binaries=()):
    print("Building Executable...")
    
    # Targeted hidden imports actually used by the app
    hidden_imports = [
        'uvicorn', 'uvicorn.logging', 'uvicorn.loops', 'uvicorn.loops.auto', 
        'uvicorn.protocols', 'uvicorn.protocols.http', 'uvicorn.protocols.http.auto', 
        'uvicorn.protocols.websockets', 'uvicorn.protocols.websockets.auto', 'uvicorn.lifespan.on',
        'webview', 'webview.platforms.winforms', 
        'yaml', 'astropy_iers_data',
        # Run by the embedded interpreter (backend/embedded_python.py), not imported by
        # the app, so PyInstaller cannot see that Skyshot's fetch_data.py needs them.
        'runpy', 'argparse', 'tarfile', 'gzip', 'zlib', 'hashlib', 'tempfile',
        'http.client', 'urllib.request', 'urllib.error', 'ssl', 'certifi',
    ]

    # Exclude unused heavy/optional packages and database drivers to speed up analysis and silence warnings
    excluded_modules = [
        'numba',
        'astropy.samp',
        'scipy',
        'sklearn',
        'matplotlib',
        'tkinter',
        'pytest',
        'IPython',
        'notebook',
        'pyvo',
        'sqlalchemy',
        'MySQLdb',
        'pysqlite2',
        'psycopg2',
        'pyarrow',
        'tables',
        'openpyxl',
        'xlrd',
        'xlsxwriter',
        'odf',
        'pyxlsb',
    ]

    entry_script = 'run.py' if os.path.exists('run.py') else 'desktop_app.py'
    
    args = [
        entry_script,
        '--name=MySkyObserver',
        '--onefile',
        # Windowed by default; pass --console to keep a console for debugging crashes.
        '--console' if '--console' in sys.argv else '--windowed',
        '--icon=NONE',
        f'--additional-hooks-dir={CUSTOM_HOOKS_DIR}',
    ]

    if '--clean' in sys.argv:
        args.append('--clean')
    
    separator = ';' if os.name == 'nt' else ':'
    
    for src, dst in datas:
        args.append(f'--add-data={src}{separator}{dst}')

    for src, dst in binaries:
        args.append(f'--add-binary={src}{separator}{dst}')

    for module in hidden_imports:
        args.append(f'--hidden-import={module}')

    for module in excluded_modules:
        args.append(f'--exclude-module={module}')
        
    PyInstaller.__main__.run(args)
    print("Build Complete! Check 'dist/MySkyObserver.exe'")

if __name__ == '__main__':
    # Data paths below (frontend/dist, catalogs, ...) are repo-relative.
    os.chdir(REPO_ROOT)
    try:
        # Run the frontend build, the Skyshot build and PyInstaller asset collection in parallel
        with ThreadPoolExecutor(max_workers=3) as executor:
            frontend_future = executor.submit(build_frontend)
            skyshot_future = executor.submit(build_skyshot)
            datas_future = executor.submit(prepare_pyinstaller_datas)
            frontend_future.result()
            skyshot_datas, skyshot_binaries = skyshot_future.result()
            datas = datas_future.result() + skyshot_datas

        build_exe(datas, skyshot_binaries)
        if not skyshot_binaries:
            print("Note: this build does not include the Skyshot plate solver (see warnings above).")
    except Exception as e:
        print(f"Build Failed: {e}")
        sys.exit(1)
