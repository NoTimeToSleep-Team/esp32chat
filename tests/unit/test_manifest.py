import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "server" / "scripts" / "make_manifest.py"


def test_manifest_hashes_ui_files(tmp_path):
    (tmp_path / "app" / "static").mkdir(parents=True)
    (tmp_path / "app" / "templates").mkdir(parents=True)
    (tmp_path / "setup").mkdir()
    (tmp_path / "app" / "version.py").write_text('__version__ = "9.9.9"\n', encoding="utf-8")
    (tmp_path / "app" / "static" / "app.js").write_text("console.log(1)\n", encoding="utf-8")
    (tmp_path / "app" / "static" / "app.css").write_text("body{}\n", encoding="utf-8")
    (tmp_path / "app" / "static" / "admin.html").write_text("<html>admin</html>\n", encoding="utf-8")
    (tmp_path / "app" / "templates" / "index.html").write_text("<html>index</html>\n", encoding="utf-8")
    (tmp_path / "setup" / "settings-schema.json").write_text(
        json.dumps({"schema_version": "v0.1.0"}), encoding="utf-8"
    )
    output = tmp_path / "manifest.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--root",
            str(tmp_path),
            "--output",
            str(output),
            "--commit",
            "deadbeef",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout
    manifest = json.loads(output.read_text(encoding="utf-8"))
    assert manifest["server_version"] == "9.9.9"
    assert manifest["git_commit"] == "deadbeef"
    expected = hashlib.sha256((tmp_path / "app" / "static" / "app.js").read_bytes()).hexdigest()
    assert manifest["ui"]["app/static/app.js"]["sha256"] == expected
