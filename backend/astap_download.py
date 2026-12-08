"""One-click install of the ASTAP command-line solver plus its D50 star database.

Downloads fixed SourceForge files (never a URL or path taken from a request), checks
each against a size and SHA-256 pinned below, and unpacks them into
``<user data dir>/astap``, where AstapCliSolver finds them. Runs in a background thread
so the UI can poll progress; an interrupted download resumes on the next start.

ASTAP replaces its download files in place when it publishes a new version, so a pin
going stale makes the download fail safely (checksum mismatch) instead of installing
an unverified file. Refresh the pins with scripts/update_astap_pins.py.
"""
import hashlib
import os
import platform
import re
import shutil
import sys
import threading
import urllib.parse
import zipfile
from typing import List, Optional

import httpx

from .config import USER_DATA_DIR

MANAGED_ASTAP_DIR = os.path.join(USER_DATA_DIR, "astap")
DOWNLOAD_DIRNAME = ".download"
SOURCEFORGE_BASE = "https://downloads.sourceforge.net/project/astap-program/"
ASTAP_HOME_URL = "https://www.hnsky.org/astap.htm"
DATABASE_NAME = "D50"

# Pinned 2026-12-08 (CLI builds of 2026-11-12; D50 database of 2023-12-04).
ASTAP_CLI_PINS = {
    "windows-x64": {
        "path": "windows_installer/astap_command-line_version_win64.zip",
        "bytes": 335981,
        "sha256": "90aff31165ac4c75e2b7ff5f896e5fa3ffb16cae3496d879c81e1d9ae2133a1f",
    },
    "linux-x64": {
        "path": "linux_installer/astap_command-line_version_Linux_amd64.zip",
        "bytes": 350846,
        "sha256": "3f19121d39d1855e6e01c1419658ec6a5e0610c554ca32dc6bf903f1146ba1b3",
    },
    "linux-arm64": {
        "path": "linux_installer/astap_command-line_version_Linux_aarch64.zip",
        "bytes": 331645,
        "sha256": "55055cf9d1daa5a96d05f624b3f0e4c61dca9da3ec43657d651528e2db5dbca7",
    },
    "linux-armhf": {
        "path": "linux_installer/astap_command-line_version_Linux_armhf.zip",
        "bytes": 348724,
        "sha256": "46144777282134874965208f87855ceceb4bbe0a11cd68289a3f340e4cc0138b",
    },
    "macos-arm64": {
        "path": "macOS installer/astap_command-line_version_macOS_M1.zip",
        "bytes": 1327719,
        "sha256": "db11b837920c7a92d604e588e907afb72cabf88999036a9ba3df3203668b91a5",
    },
    "macos-x64": {
        "path": "macOS installer/astap_command-line_version_macOS_x86_64.zip",
        "bytes": 1447675,
        "sha256": "d7fb7e9a0e101aaa0b664b52a0c2e9eca2ceae62d36e7c1053f66562cca10f99",
    },
}
ASTAP_DATABASE_PIN = {
    "path": "star_databases/d50_star_database.zip",
    "bytes": 901308858,
    "sha256": "ca89a958ca0808185f0e546541b4ac73addc40fee4ad8bdd8bb79981c1dd8b43",
}

# Star database files: <db>_<tile>.<ext>, e.g. d50_0101.1476, w08_0101.001.
_STAR_DB_FILE_RE = re.compile(r"^[a-z]\d{2}_\d{4}\.\d{1,4}$", re.IGNORECASE)
_CLI_NAMES = ("astap_cli.exe", "astap_cli")
_CHUNK = 1024 * 1024
# Refuse archives that unpack to more than this many times their pinned size.
_MAX_EXPANSION = 4


def platform_key(system: Optional[str] = None, machine: Optional[str] = None) -> Optional[str]:
    system = (system or sys.platform).lower()
    machine = (machine or platform.machine() or "").lower()
    if system.startswith("win"):
        # Windows on ARM runs the x64 build under emulation.
        return "windows-x64"
    if system == "darwin":
        return "macos-arm64" if machine in ("arm64", "aarch64") else "macos-x64"
    if system.startswith("linux"):
        if machine in ("x86_64", "amd64"):
            return "linux-x64"
        if machine in ("aarch64", "arm64"):
            return "linux-arm64"
        if machine.startswith("armv7") or machine.startswith("armv6") or machine == "armhf":
            return "linux-armhf"
    return None


def find_star_database_dir(exe_path: Optional[str]) -> Optional[str]:
    """Folder holding an ASTAP star database next to the given executable, if any."""
    if not exe_path:
        return None
    folder = os.path.dirname(os.path.abspath(exe_path))
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if _STAR_DB_FILE_RE.match(entry.name) and entry.is_file():
                    return folder
    except OSError:
        pass
    return None


def _managed_exe() -> Optional[str]:
    for name in _CLI_NAMES:
        cand = os.path.join(MANAGED_ASTAP_DIR, name)
        if os.path.isfile(cand):
            return cand
    return None


def _cli_name() -> str:
    return "astap_cli.exe" if sys.platform == "win32" else "astap_cli"


class _Cancelled(Exception):
    pass


class AstapDownloader:
    def __init__(self):
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._cancel = threading.Event()
        self._state = "idle"  # idle | running | done | error | cancelled
        self._phase = ""
        self._message = ""
        self._items: List[dict] = []
        self._done_bytes: dict = {}

    # --- what needs downloading ---------------------------------------------------

    @staticmethod
    def _wanted_items() -> List[dict]:
        """Archives still missing from the managed install, database first: the CLI is
        installed last, so the solver never switches to a managed CLI without its
        database."""
        key = platform_key()
        items = []
        if find_star_database_dir(os.path.join(MANAGED_ASTAP_DIR, _cli_name())) is None:
            items.append({"kind": "database", **ASTAP_DATABASE_PIN})
        if key and (items or _managed_exe() is None):
            items.append({"kind": "cli", **ASTAP_CLI_PINS[key]})
        return items

    def get_status(self, astap_exe: Optional[str]) -> dict:
        with self._lock:
            state, phase, message = self._state, self._phase, self._message
            total = sum(it["bytes"] for it in self._items)
            done = sum(self._done_bytes.values())

        installed = bool(astap_exe and find_star_database_dir(astap_exe))
        reason = ""
        if platform_key() is None:
            reason = (
                f"No ASTAP command-line build is available for this system "
                f"({sys.platform}/{platform.machine()}). Install ASTAP from {ASTAP_HOME_URL}."
            )
        wanted = [] if reason else self._wanted_items()
        if state != "running":
            phase = ""
        return {
            "state": state,
            "phase": phase,
            "message": message,
            "bytes_done": done if state == "running" else 0,
            "bytes_total": total,
            "percent": round(done * 100.0 / total, 1) if total and state == "running" else 0.0,
            "dest": MANAGED_ASTAP_DIR,
            "installed": installed,
            "database": DATABASE_NAME,
            "can_download": not reason and not installed and bool(wanted) and state != "running",
            "unavailable_reason": reason,
            "download_size_bytes": sum(it["bytes"] for it in wanted),
            "home_url": ASTAP_HOME_URL,
        }

    # --- control ----------------------------------------------------------------------

    def start(self, astap_exe: Optional[str]) -> None:
        if astap_exe and find_star_database_dir(astap_exe):
            raise ValueError("ASTAP and a star database are already installed.")
        if platform_key() is None:
            raise ValueError(f"No ASTAP command-line build is available for this system. See {ASTAP_HOME_URL}.")
        items = self._wanted_items()
        if not items:
            raise ValueError("ASTAP is already installed.")

        with self._lock:
            if self._state == "running":
                raise ValueError("An ASTAP download is already running.")
            cache = os.path.join(MANAGED_ASTAP_DIR, DOWNLOAD_DIRNAME)
            os.makedirs(cache, exist_ok=True)
            have = sum(self._partial_size(cache, it) for it in items)
            # Archive plus its unpacked copy, with some headroom.
            total = sum(it["bytes"] for it in items)
            needed = int((total - have) + total * 1.15)
            free = shutil.disk_usage(cache).free
            if free < needed:
                raise ValueError(
                    f"Not enough free disk space in {MANAGED_ASTAP_DIR}: need about "
                    f"{needed / 1e9:.1f} GB, {free / 1e9:.1f} GB available."
                )
            self._items = items
            self._done_bytes = {it["path"]: 0 for it in items}
            self._cancel.clear()
            self._state = "running"
            self._phase = "downloading"
            self._message = "Downloading ASTAP…"
            self._thread = threading.Thread(target=self._run, args=(items, cache), daemon=True)
            self._thread.start()

    def cancel(self) -> None:
        with self._lock:
            if self._state != "running":
                return
            self._cancel.set()
            thread = self._thread
        if thread is not None:
            thread.join(timeout=15)

    # --- worker -------------------------------------------------------------------------

    @staticmethod
    def _archive_name(item: dict) -> str:
        return os.path.basename(item["path"])

    def _partial_size(self, cache: str, item: dict) -> int:
        name = self._archive_name(item)
        for cand in (name, name + ".part"):
            try:
                return min(item["bytes"], os.path.getsize(os.path.join(cache, cand)))
            except OSError:
                continue
        return 0

    def _set_progress(self, item: dict, done: int) -> None:
        with self._lock:
            self._done_bytes[item["path"]] = done

    def _run(self, items: List[dict], cache: str) -> None:
        try:
            archives = []
            with httpx.Client(
                follow_redirects=True,
                timeout=httpx.Timeout(30.0, read=120.0),
                headers={"User-Agent": "MySkyObserver"},
            ) as client:
                for item in items:
                    archives.append(self._download(client, item, cache))
            with self._lock:
                self._phase = "installing"
                self._message = "Unpacking ASTAP…"
            for item, archive in zip(items, archives):
                self._install(item, archive)
            shutil.rmtree(cache, ignore_errors=True)
            final_state, message = "done", f"ASTAP and the {DATABASE_NAME} star database are installed."
        except _Cancelled:
            final_state, message = "cancelled", "Download cancelled. Starting again resumes where it stopped."
        except Exception as exc:  # reported to the UI, never raised into the server
            final_state, message = "error", str(exc) or exc.__class__.__name__
        with self._lock:
            self._state = final_state
            self._message = message
            self._phase = ""

    def _download(self, client: httpx.Client, item: dict, cache: str) -> str:
        name = self._archive_name(item)
        final = os.path.join(cache, name)
        part = final + ".part"
        if os.path.isfile(final) and os.path.getsize(final) == item["bytes"]:
            self._verify(final, item)
            self._set_progress(item, item["bytes"])
            return final

        url = SOURCEFORGE_BASE + urllib.parse.quote(item["path"])
        offset = os.path.getsize(part) if os.path.isfile(part) else 0
        if offset >= item["bytes"]:
            os.remove(part)
            offset = 0
        headers = {"Range": f"bytes={offset}-"} if offset else {}
        with client.stream("GET", url, headers=headers) as resp:
            if resp.status_code == 200:
                offset = 0  # server ignored the range request: start over
            elif not (resp.status_code == 206 and offset):
                resp.raise_for_status()
                raise ValueError(f"{name}: unexpected HTTP {resp.status_code} from SourceForge.")
            mode = "ab" if offset else "wb"
            done = offset
            self._set_progress(item, done)
            with open(part, mode) as out:
                for chunk in resp.iter_bytes(_CHUNK):
                    if self._cancel.is_set():
                        raise _Cancelled()
                    done += len(chunk)
                    if done > item["bytes"]:
                        raise ValueError(f"{name}: download is larger than expected.")
                    out.write(chunk)
                    self._set_progress(item, done)
        if done != item["bytes"]:
            raise ValueError(f"{name}: download incomplete ({done} of {item['bytes']} bytes). Try again.")
        try:
            self._verify(part, item)
        except ValueError:
            os.remove(part)
            raise
        os.replace(part, final)
        return final

    def _verify(self, path: str, item: dict) -> None:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while True:
                if self._cancel.is_set():
                    raise _Cancelled()
                block = f.read(_CHUNK)
                if not block:
                    break
                h.update(block)
        if h.hexdigest() != item["sha256"]:
            raise ValueError(
                f"{os.path.basename(path)} does not match its pinned checksum. ASTAP may have "
                f"published a new version; update My Sky Observer or install ASTAP from {ASTAP_HOME_URL}."
            )

    def _install(self, item: dict, archive: str) -> None:
        if item["kind"] == "cli":
            wanted = lambda n: n.lower() in _CLI_NAMES  # noqa: E731
        else:
            wanted = lambda n: bool(_STAR_DB_FILE_RE.match(n))  # noqa: E731
        os.makedirs(MANAGED_ASTAP_DIR, exist_ok=True)
        budget = item["bytes"] * _MAX_EXPANSION
        installed = 0
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                # Only plain file names we expect; any folder prefix is dropped, so a
                # member can never land outside the install folder.
                base = info.filename.replace("\\", "/").rsplit("/", 1)[-1]
                if not wanted(base):
                    continue
                if self._cancel.is_set():
                    raise _Cancelled()
                if item["kind"] == "cli":
                    base = _cli_name()
                dest = os.path.join(MANAGED_ASTAP_DIR, base)
                tmp = dest + ".tmp"
                with zf.open(info) as src, open(tmp, "wb") as out:
                    while True:
                        block = src.read(_CHUNK)
                        if not block:
                            break
                        budget -= len(block)
                        if budget < 0:
                            raise ValueError(f"{os.path.basename(archive)} unpacks to more data than expected.")
                        out.write(block)
                if item["kind"] == "cli" and sys.platform != "win32":
                    os.chmod(tmp, 0o755)
                os.replace(tmp, dest)
                installed += 1
        if not installed:
            raise ValueError(f"{os.path.basename(archive)} did not contain the expected ASTAP files.")


astap_downloader = AstapDownloader()
