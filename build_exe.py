import os
import shutil
import sys
import warnings
import subprocess
from concurrent.futures import ThreadPoolExecutor
import PyInstaller.__main__
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

# Increase recursion limit for complex library analysis
sys.setrecursionlimit(5000)

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
CUSTOM_HOOKS_DIR = os.path.join(REPO_ROOT, "build", "_pyi_hooks")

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

def build_exe(datas):
    print("Building Executable...")
    
    # Targeted hidden imports actually used by the app
    hidden_imports = [
        'uvicorn', 'uvicorn.logging', 'uvicorn.loops', 'uvicorn.loops.auto', 
        'uvicorn.protocols', 'uvicorn.protocols.http', 'uvicorn.protocols.http.auto', 
        'uvicorn.protocols.websockets', 'uvicorn.protocols.websockets.auto', 'uvicorn.lifespan.on',
        'webview', 'webview.platforms.winforms', 
        'yaml', 'astropy_iers_data'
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
        # Run frontend build and PyInstaller asset collection in parallel
        with ThreadPoolExecutor(max_workers=2) as executor:
            frontend_future = executor.submit(build_frontend)
            datas_future = executor.submit(prepare_pyinstaller_datas)
            frontend_future.result()
            datas = datas_future.result()

        build_exe(datas)
    except Exception as e:
        print(f"Build Failed: {e}")
        sys.exit(1)
