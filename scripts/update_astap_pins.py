"""Recompute the size + SHA-256 pins for the in-app ASTAP download.

ASTAP replaces its SourceForge files in place when it releases a new build, after which
the in-app download fails its checksum check. Run this, review the output, and paste
the new values into ASTAP_CLI_PINS / ASTAP_DATABASE_PIN in backend/astap_download.py.

    python scripts/update_astap_pins.py              # CLI builds only (~5 MB)
    python scripts/update_astap_pins.py --database   # also the ~900 MB D50 database

Each file is also checked against the MD5 that SourceForge's own file feed lists, which
catches a corrupted or tampered mirror download.
"""
import argparse
import hashlib
import os
import re
import sys
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.astap_download import (  # noqa: E402
    ASTAP_CLI_PINS,
    ASTAP_DATABASE_PIN,
    SOURCEFORGE_BASE,
)

RSS_URL = "https://sourceforge.net/projects/astap-program/rss?path=/{folder}&limit=100"


def sourceforge_md5s(folder: str) -> dict:
    url = RSS_URL.format(folder=urllib.parse.quote(folder))
    req = urllib.request.Request(url, headers={"User-Agent": "MySkyObserver"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        text = resp.read().decode("utf-8", "replace")
    out = {}
    for item in re.findall(r"<item>(.*?)</item>", text, re.S):
        title = re.search(r"<title><!\[CDATA\[(.*?)\]\]></title>", item)
        md5 = re.search(r'<media:hash algo="md5">([0-9a-f]{32})</media:hash>', item)
        if title and md5:
            out[title.group(1).lstrip("/")] = md5.group(1)
    return out


def measure(path: str) -> tuple:
    url = SOURCEFORGE_BASE + urllib.parse.quote(path)
    sha, md5, size = hashlib.sha256(), hashlib.md5(), 0
    req = urllib.request.Request(url, headers={"User-Agent": "MySkyObserver"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        for block in iter(lambda: resp.read(1 << 20), b""):
            sha.update(block)
            md5.update(block)
            size += len(block)
    return size, sha.hexdigest(), md5.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--database", action="store_true", help="also re-pin the D50 database")
    args = ap.parse_args()

    entries = [(f"ASTAP_CLI_PINS[{k!r}]", v["path"]) for k, v in ASTAP_CLI_PINS.items()]
    if args.database:
        entries.append(("ASTAP_DATABASE_PIN", ASTAP_DATABASE_PIN["path"]))

    feeds = {}
    failed = False
    for label, path in entries:
        folder = path.rsplit("/", 1)[0]
        if folder not in feeds:
            feeds[folder] = sourceforge_md5s(folder)
        size, sha, md5 = measure(path)
        expected_md5 = feeds[folder].get(path)
        if expected_md5 != md5:
            print(f"# {label}: MD5 {md5} does not match SourceForge's {expected_md5}; NOT pinned")
            failed = True
            continue
        print(f'{label}: "path": "{path}", "bytes": {size}, "sha256": "{sha}"')
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
