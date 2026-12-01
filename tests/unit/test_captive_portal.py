import http.client
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "server" / "scripts" / "captive_portal.py"


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_captive_portal_redirects_every_http_request():
    port = free_port()
    env = os.environ.copy()
    env.update(
        {
            "LC_CAPTIVE_BIND": "127.0.0.1",
            "LC_CAPTIVE_PORT": str(port),
            "LC_PORTAL_URL": "http://192.168.4.1:18080/",
        }
    )
    process = subprocess.Popen(
        [sys.executable, str(SCRIPT)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )
    try:
        deadline = time.time() + 5
        last_error = None
        while time.time() < deadline:
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
                conn.request("GET", "/generate_204")
                response = conn.getresponse()
                assert response.status == 302
                assert response.getheader("Location") == "http://192.168.4.1:18080/"
                response.read()
                conn.close()
                return
            except OSError as exc:
                last_error = exc
                time.sleep(0.1)
        raise AssertionError(f"portal did not start: {last_error}")
    finally:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
