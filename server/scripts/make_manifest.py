#!/usr/bin/env python3
"""Build a small, verifiable manifest for a server tree.

The installer and `lc doctor` use it to prove that the files copied to the
device are the same ones that were tested/built, especially the web UI where a
stale app.js next to a new admin.html is hard to notice from /health alone.

Usage:
    python3 make_manifest.py --root server --output server/manifest.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

UI_FILES = (
    "app/static/app.js",
    "app/static/app.css",
    "app/static/admin.html",
    "app/templates/index.html",
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_version(root: Path) -> str:
    text = (root / "app" / "version.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*"([^"]+)"', text, re.M)
    if not match:
        raise SystemExit("cannot read __version__ from app/version.py")
    return match.group(1)


def read_schema_version(root: Path) -> str:
    try:
        data = json.loads((root / "setup" / "settings-schema.json").read_text(encoding="utf-8"))
        return str(data.get("schema_version", ""))
    except (OSError, json.JSONDecodeError):
        return ""


def git_commit(root: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short=12", "HEAD"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except OSError:
        pass
    return "unknown"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the Local Chat server manifest")
    parser.add_argument("--root", default="server", help="server tree root")
    parser.add_argument("--output", default="", help="output manifest path")
    parser.add_argument("--version", default="", help="server version (default: app/version.py)")
    parser.add_argument("--commit", default="", help="git commit (default: read from git)")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    output = Path(args.output) if args.output else root / "manifest.json"
    version = args.version or read_version(root)
    commit = args.commit or git_commit(root)
    missing = [name for name in UI_FILES if not (root / name).is_file()]
    if missing:
        raise SystemExit("manifest: missing UI files: " + ", ".join(missing))

    manifest = {
        "manifest_version": 1,
        "server_version": version,
        "schema_version": read_schema_version(root),
        "git_commit": commit,
        "built_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "ui": {name: {"sha256": sha256(root / name)} for name in UI_FILES},
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
