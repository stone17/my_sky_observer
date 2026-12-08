"""Run a standalone Python script with the packaged app's own interpreter.

A PyInstaller build has no ``python`` to hand a script to: ``sys.executable`` is the app
itself. The desktop launcher (run.py) recognises RUN_SCRIPT_FLAG as its first argument
and hands over to run_script() before importing anything heavy, so the app can start
itself as a plain Python interpreter for a helper script such as Skyshot's stdlib-only
index downloader (tools/fetch_data.py).

Deliberately import-light: it runs before the web server and GUI modules are loaded.
"""
import os
import runpy
import sys

RUN_SCRIPT_FLAG = "--mso-run-python-script"


def self_python_command() -> list:
    """Argument prefix that makes this packaged app run a script: [exe, flag]."""
    return [sys.executable, RUN_SCRIPT_FLAG]


def _ensure_std_streams() -> None:
    # A windowed (no-console) build starts with sys.stdout/stderr set to None. The
    # parent pipes our output, so reattach the inherited handles when they are valid.
    for name, fd in (("stdout", 1), ("stderr", 2)):
        if getattr(sys, name) is not None:
            continue
        try:
            stream = open(fd, "w", encoding="utf-8", errors="replace", buffering=1, closefd=False)
        except OSError:
            stream = open(os.devnull, "w", encoding="utf-8")
        setattr(sys, name, stream)


def run_script(argv: list) -> int:
    """Run argv[0] as __main__ with argv as sys.argv, like `python script args...`."""
    if not argv:
        print("usage: <app> " + RUN_SCRIPT_FLAG + " SCRIPT [ARGS...]", file=sys.stderr)
        return 2
    _ensure_std_streams()
    script = os.path.abspath(argv[0])
    if not os.path.isfile(script):
        print(f"Script not found: {script}", file=sys.stderr)
        return 2
    sys.argv = [script, *argv[1:]]
    # `python script.py` puts the script's folder first on sys.path (fetch_data.py
    # imports its sibling modules); run_path() does not do that for a file.
    sys.path.insert(0, os.path.dirname(script))
    try:
        runpy.run_path(script, run_name="__main__")
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        print(code, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0
