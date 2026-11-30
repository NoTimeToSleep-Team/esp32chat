#!/usr/bin/env python3
"""Minimal captive portal redirect for the LC-Hub Wi-Fi AP.

Every HTTP request on port 80 is answered with a 302 to the chat portal.
AP clients resolve all DNS names to 192.168.4.1 (see the dnsmasq wildcard),
so phone/tablet captive-portal probes land here and open the portal.
"""
from __future__ import annotations

import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORTAL_URL = os.environ.get("LC_PORTAL_URL", "http://192.168.4.1:18080/")
LISTEN_HOST = os.environ.get("LC_CAPTIVE_BIND", "0.0.0.0")
LISTEN_PORT = int(os.environ.get("LC_CAPTIVE_PORT", "80"))


class Handler(BaseHTTPRequestHandler):
    server_version = "LC-Captive/1.0"
    sys_version = ""

    def _redirect(self) -> None:
        self.send_response(302)
        self.send_header("Location", PORTAL_URL)
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Connection", "close")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = _redirect
    do_HEAD = _redirect
    do_POST = _redirect
    do_CONNECT = _redirect

    def log_message(self, fmt: str, *args) -> None:
        return


class Server(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    with Server((LISTEN_HOST, LISTEN_PORT), Handler) as httpd:
        httpd.serve_forever()


if __name__ == "__main__":
    main()
