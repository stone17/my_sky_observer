"""One-click download of the Skyshot plate-solving index from inside the app.

Wraps Skyshot's own pinned, checksum-verifying downloader (``tools/fetch_data.py`` from
the skyshot-solver checkout, ``/opt/skyshot/tools`` in the Docker image, or
``vendor/skyshot/tools`` bundled into the desktop app by build_exe.py) instead of
reimplementing it, and runs it as a background process so the UI can poll progress.
The desktop app runs it with its own embedded Python (see embedded_python.py).

The command it runs is fixed; no request field controls a path or argument. The
destination is the configured Skyshot index folder, else MSO_SKYSHOT_INDEX (Docker
volume), else ``<user data dir>/skyshot-index``.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from typing import Optional

from .config import BUNDLED_TOOLS_DIR, IS_FROZEN, USER_DATA_DIR
from .embedded_python import self_python_command

PRESET = "full"
DEFAULT_INDEX_ROOT = os.path.join(USER_DATA_DIR, "skyshot-index")
CACHE_DIRNAME = ".download-cache"  # dot-dir: skipped by SkyshotCliSolver._find_index_dir
DOCKER_TOOLS_DIR = "/opt/skyshot/tools"
BUNDLED_SKYSHOT_DIR = os.path.join(BUNDLED_TOOLS_DIR, "skyshot")
_RELEASE_DIR_RE = re.compile(r"^[0-9][0-9A-Za-z._-]{0,63}$")
_ARCHIVE_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")


def configured_index_root(settings: Optional[dict]) -> str:
    """Folder the index is downloaded into (and searched by the solver as a fallback)."""
    ps_cfg = (settings or {}).get("plate_solver") or {}
    configured = str(ps_cfg.get("skyshot_index_path") or "").strip()
    if not configured:
        configured = os.environ.get("MSO_SKYSHOT_INDEX", "").strip()
    if not configured:
        return DEFAULT_INDEX_ROOT
    return os.path.abspath(os.path.expanduser(configured))


def find_fetch_script(settings: Optional[dict], skyshot_exe: Optional[str]) -> Optional[str]:
    """Locate tools/fetch_data.py: env override, Docker image, the skyshot-solver
    checkout that the configured/detected executable lives in, or the copy bundled
    into the desktop app."""
    candidates = []
    env_tools = os.environ.get("MSO_SKYSHOT_TOOLS", "").strip()
    if env_tools:
        candidates.append(os.path.abspath(os.path.expanduser(env_tools)))
    candidates.append(DOCKER_TOOLS_DIR)

    ps_cfg = (settings or {}).get("plate_solver") or {}
    configured = str(ps_cfg.get("skyshot_path") or "").strip()
    starts = []
    if configured:
        starts.append(os.path.abspath(os.path.expanduser(configured)))
    if skyshot_exe:
        starts.append(os.path.dirname(os.path.abspath(skyshot_exe)))
    for start in starts:
        # <repo>/target/release/skyshot -> <repo>/tools
        cur = start if os.path.isdir(start) else os.path.dirname(start)
        for _ in range(4):
            candidates.append(os.path.join(cur, "tools"))
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
    candidates.append(os.path.join(BUNDLED_SKYSHOT_DIR, "tools"))

    for tools_dir in candidates:
        script = os.path.join(tools_dir, "fetch_data.py")
        if os.path.isfile(script):
            return script
    return None


def find_release(fetch_script: str) -> Optional[str]:
    """Newest pinned release catalogue shipped next to the downloader."""
    releases_dir = os.path.join(
        os.path.dirname(os.path.dirname(fetch_script)), "provenance", "data-releases"
    )
    try:
        names = sorted(
            (n for n in os.listdir(releases_dir) if _RELEASE_DIR_RE.match(n)), reverse=True
        )
    except OSError:
        return None
    for name in names:
        path = os.path.join(releases_dir, name, "release.json")
        if os.path.isfile(path):
            return path
    return None


def _preset_archives(release_path: str, preset: str = PRESET) -> list:
    """[(archive_name, bytes)] for the preset, from the trusted local catalogue."""
    with open(release_path, "r", encoding="utf-8") as f:
        release = json.load(f)
    artifacts = {a["bundle_id"]: a for a in release.get("artifacts", [])}
    out = []
    for bundle_id in (release.get("presets", {}).get(preset) or {}).values():
        art = artifacts[bundle_id]
        name = str(art["archive"])
        if not _ARCHIVE_RE.match(name):
            raise ValueError("invalid archive name in Skyshot release catalogue")
        out.append((name, int(art["bytes"])))
    return out


def python_command() -> Optional[list]:
    """Command prefix that runs fetch_data.py, which needs Python 3.11+.

    A packaged (frozen) app runs it with its own embedded interpreter (no Python needs
    to be installed); a source checkout uses the interpreter it runs on. Only an older
    interpreter falls back to a python on PATH."""
    if sys.version_info >= (3, 11):
        if IS_FROZEN:
            return self_python_command()
        return [sys.executable, "-E", "-s"]
    for name in ("python3", "python", "py"):
        found = shutil.which(name)
        if found:
            return [found, "-E", "-s"]
    return None


def _child_env() -> Optional[dict]:
    """A packaged app's Python may have no CA bundle of its own (python.org builds on
    macOS); point urllib at certifi's, which the app bundles for httpx."""
    if not IS_FROZEN or os.environ.get("SSL_CERT_FILE"):
        return None
    try:
        import certifi
    except ImportError:
        return None
    env = dict(os.environ)
    env["SSL_CERT_FILE"] = certifi.where()
    return env


class SkyshotIndexDownloader:
    def __init__(self):
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._cancel_requested = False
        self._state = "idle"  # idle | running | done | error | cancelled
        self._message = ""
        self._log = deque(maxlen=40)
        self._dest = ""
        self._cache = ""
        self._archives: list = []
        self._started_at = 0.0

    # --- status ---------------------------------------------------------------

    def _bytes_done(self) -> int:
        done = 0
        for name, size in self._archives:
            for cand in (name, name + ".part"):
                path = os.path.join(self._cache, cand)
                try:
                    done += min(size, os.path.getsize(path))
                    break
                except OSError:
                    continue
        return done

    def get_status(self, settings: Optional[dict], index_found: bool, skyshot_exe: Optional[str]) -> dict:
        with self._lock:
            state, message = self._state, self._message
            log = list(self._log)
            total = sum(b for _, b in self._archives)
            done = self._bytes_done() if self._archives and state == "running" else 0
            dest = self._dest

        script = find_fetch_script(settings, skyshot_exe)
        release = find_release(script) if script else None
        reason = ""
        if not script:
            reason = (
                "Skyshot's downloader (tools/fetch_data.py) was not found. Set the Skyshot "
                "path to your skyshot-solver checkout (the folder you ran cargo build in)."
            )
        elif not release:
            reason = "Skyshot's pinned release catalogue (provenance/data-releases) is missing."
        elif not python_command():
            reason = "A Python 3.11+ interpreter is needed to run Skyshot's downloader."

        size_bytes = 0
        if release:
            try:
                size_bytes = sum(b for _, b in _preset_archives(release))
            except (OSError, ValueError, KeyError, TypeError):
                pass

        phase = ""
        if state == "running":
            phase = "installing" if total and done >= total else "downloading"
        return {
            "state": state,
            "phase": phase,
            "message": message,
            "log_tail": log[-8:],
            "bytes_done": done,
            "bytes_total": total,
            "percent": round(done * 100.0 / total, 1) if total else 0.0,
            "dest": dest,
            "index_root": configured_index_root(settings),
            "installed": index_found,
            "can_download": not reason and not index_found and state != "running",
            "unavailable_reason": reason,
            "download_size_bytes": size_bytes,
            "preset": PRESET,
        }

    # --- control --------------------------------------------------------------

    def start(self, settings: Optional[dict], index_found: bool, skyshot_exe: Optional[str]) -> None:
        if index_found:
            raise ValueError("A Skyshot index is already installed.")
        script = find_fetch_script(settings, skyshot_exe)
        if not script:
            raise ValueError(
                "Skyshot's downloader (tools/fetch_data.py) was not found. Set the Skyshot "
                "path to your skyshot-solver checkout first."
            )
        release = find_release(script)
        if not release:
            raise ValueError("Skyshot's pinned release catalogue was not found next to fetch_data.py.")
        python = python_command()
        if not python:
            raise ValueError("A Python 3.11+ interpreter is needed to run Skyshot's downloader.")

        archives = _preset_archives(release)
        release_name = os.path.basename(os.path.dirname(release))
        root = configured_index_root(settings)
        dest = os.path.join(root, f"skyshot-{PRESET}-{release_name}")
        cache = os.path.join(root, CACHE_DIRNAME, release_name)

        with self._lock:
            if self._state == "running":
                raise ValueError("A Skyshot index download is already running.")
            os.makedirs(cache, exist_ok=True)

            # Room for the archive plus its unpacked copy, with some headroom.
            total = sum(b for _, b in archives)
            have = sum(
                os.path.getsize(os.path.join(cache, n))
                for n, _ in archives
                if os.path.isfile(os.path.join(cache, n))
            )
            needed = int((total - have) + total * 1.15)
            free = shutil.disk_usage(cache).free
            if free < needed:
                raise ValueError(
                    f"Not enough free disk space in {root}: need about {needed / 1e9:.1f} GB, "
                    f"{free / 1e9:.1f} GB available."
                )

            # Clean up what an interrupted earlier run left behind. fetch_data.py refuses an
            # existing destination, and install_data.py marks a failed one with .incomplete.
            if os.path.isdir(dest) and os.path.isfile(os.path.join(dest, ".incomplete")):
                shutil.rmtree(dest, ignore_errors=True)
            if os.path.exists(dest):
                raise ValueError(
                    f"{dest} already exists but holds no usable index. Remove it and try again."
                )
            stale_lock = os.path.join(cache, ".download.lock")
            if os.path.isfile(stale_lock):
                os.remove(stale_lock)

            cmd = [
                *python, script,
                "--release", release,
                "--preset", PRESET,
                "--cache", cache,
                "--dest", dest,
            ]
            popen_kwargs = {}
            if sys.platform == "win32":
                popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._proc = subprocess.Popen(
                cmd,
                cwd=root,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=_child_env(),
                **popen_kwargs,
            )
            self._state = "running"
            self._message = "Downloading Skyshot index…"
            self._log.clear()
            self._dest = dest
            self._cache = cache
            self._archives = archives
            self._cancel_requested = False
            self._started_at = time.time()
            proc = self._proc

        threading.Thread(target=self._watch, args=(proc,), daemon=True).start()

    def _watch(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                with self._lock:
                    self._log.append(line)
        rc = proc.wait()
        with self._lock:
            lock_file = os.path.join(self._cache, ".download.lock")
            if os.path.isfile(lock_file):
                try:
                    os.remove(lock_file)
                except OSError:
                    pass
            if self._cancel_requested:
                self._state = "cancelled"
                self._message = "Download cancelled. Starting again resumes where it stopped."
            elif rc == 0:
                self._state = "done"
                self._message = "Skyshot index installed."
                # The verified archive is no longer needed once unpacked (~840 MB).
                shutil.rmtree(os.path.dirname(self._cache), ignore_errors=True)
            else:
                self._state = "error"
                last = next((ln for ln in reversed(self._log) if ln.strip()), "")
                self._message = last or f"Skyshot downloader exited with code {rc}."
            self._proc = None

    def cancel(self) -> None:
        with self._lock:
            proc = self._proc
            if proc is None or self._state != "running":
                return
            self._cancel_requested = True
        try:
            if sys.platform == "win32":
                proc.terminate()
            else:
                # SIGINT lets fetch_data.py run its finally block and release its lock.
                proc.send_signal(signal.SIGINT)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except ProcessLookupError:
            pass


skyshot_index_downloader = SkyshotIndexDownloader()
