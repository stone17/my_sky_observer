"""Desktop wrapper: runs the FastAPI backend on a free loopback port and opens it in a
pywebview window."""
import sys

if __name__ == "__main__" and len(sys.argv) > 1:
    # The packaged app doubles as a Python interpreter for helper scripts (Skyshot's
    # index downloader); hand over before the server and GUI modules are imported.
    from backend.embedded_python import RUN_SCRIPT_FLAG, run_script

    if sys.argv[1] == RUN_SCRIPT_FLAG:
        sys.exit(run_script(sys.argv[2:]))

import json
import os
import secrets
import socket
import threading
import time
from urllib.request import urlopen

import uvicorn
import webview

DEBUG = False
WINDOW_TITLE = "My Sky Observer"

# Unique per launch so the readiness probe can tell our server from a foreign one.
os.environ.setdefault("MSO_INSTANCE_TOKEN", secrets.token_hex(16))

from backend.main import APP_SIGNATURE, app  # noqa: E402  (needs the env var above)


def find_free_port(host: str = "127.0.0.1") -> int:
    """Ask the OS for an unused port. Prefer 8000 so bookmarks/dev URLs keep working."""
    for candidate in (8000, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, candidate))
            except OSError:
                continue
            return sock.getsockname()[1]
    raise RuntimeError("No free local port available")


def run_server(port: int):
    uvicorn.run(app, host="127.0.0.1", port=port)


def wait_for_server(base_url: str, server_thread: threading.Thread, timeout: float = 20.0) -> bool:
    """Wait until /api/health answers with OUR signature and instance token."""
    expected_token = os.environ["MSO_INSTANCE_TOKEN"]
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not server_thread.is_alive():
            print("Error: the backend server thread exited during startup.")
            return False
        try:
            with urlopen(f"{base_url}/api/health", timeout=2) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            if payload.get("app") == APP_SIGNATURE and payload.get("instance") == expected_token:
                print("Server is up!")
                return True
            print("Error: another application is answering on this port.")
            return False
        except Exception:
            time.sleep(0.1)
    print("Error: Server did not start within the timeout period.")
    return False


def main():
    port = find_free_port()
    base_url = f"http://127.0.0.1:{port}"

    server_thread = threading.Thread(target=run_server, args=(port,), daemon=True)
    server_thread.start()

    if not wait_for_server(base_url, server_thread):
        print("Server failed to start. Exiting.")
        return

    entry_url = f"{base_url}/?t={int(time.time())}"
    try:
        webview.create_window(
            WINDOW_TITLE,
            entry_url,
            width=1400,
            height=900,
            resizable=True,
            background_color="#111827",
        )
        webview.start(debug=DEBUG)
    except Exception as e:
        print(f"Failed to create webview window: {e}")
    finally:
        print("Application finished.")


if __name__ == "__main__":
    main()
