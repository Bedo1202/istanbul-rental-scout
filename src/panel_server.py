"""
Open the listing panel with a "Sil" button for each listing:

    python src/panel_server.py

Starts a small web server on this computer only (127.0.0.1), opens the
panel in the browser and stops by itself after IDLE_MINUTES without a
request. The page is built from the database on every load, so it always
shows the current state. Deleted listings are kept in the database
(hidden_listings) and are never reported again; the "Silinen" tab can
bring them back.

If the server is already running, only the browser is opened.

Safety: the server listens on 127.0.0.1 only, accepts requests only for
its own address (Host header) and changes data only with the random
token embedded in the page it served, so another web site open in the
browser cannot delete listings.
"""

import argparse
import hmac
import json
import secrets
import socket
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import main
from database import db_manager
from notifications.panel import build_rows, render_panel


HOST = "127.0.0.1"
DEFAULT_PORT = 8765
IDLE_MINUTES = 30
MAX_BODY_BYTES = 64 * 1024
MAX_IDS = 500


def panel_page(token):
    """The panel built from the database, with delete buttons."""

    db_manager.initialize_database()

    listings, hidden = main.load_listings()
    profile = main.load_search_profile()
    rows = build_rows(listings, profile, hidden)

    return render_panel(rows, datetime.now(), api_token=token, profile=profile)


def parse_hide_request(body):
    """
    {"ids": [int, ...], "hidden": bool} -> (ids, hidden).
    Raises ValueError for anything else.
    """

    data = json.loads(body)

    if not isinstance(data, dict):
        raise ValueError("object expected")

    ids = data.get("ids")
    hidden = data.get("hidden")

    if (
        not isinstance(ids, list)
        or not ids
        or len(ids) > MAX_IDS
        or not all(
            isinstance(i, int) and not isinstance(i, bool) and i > 0
            for i in ids
        )
    ):
        raise ValueError("ids must be a list of listing numbers")

    if not isinstance(hidden, bool):
        raise ValueError("hidden must be true or false")

    return ids, hidden


def make_handler(token, port, touch=lambda: None):

    allowed_hosts = {f"{HOST}:{port}", f"localhost:{port}"}

    class PanelHandler(BaseHTTPRequestHandler):

        server_version = "RentalScoutPanel"

        def log_message(self, format, *args):     # noqa: A002
            pass    # pythonw has no console

        def _send(self, status, body, content_type):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(data)

        def _json(self, status, data):
            self._send(status, json.dumps(data), "application/json")

        def _host_ok(self):
            # Refuses DNS rebinding: a page on another name that
            # resolves to 127.0.0.1.
            return self.headers.get("Host", "") in allowed_hosts

        def do_GET(self):     # noqa: N802
            touch()

            if not self._host_ok():
                return self._send(403, "Forbidden", "text/plain")

            if self.path not in ("/", "/index.html"):
                return self._send(404, "Not found", "text/plain")

            try:
                page = panel_page(token)
            except Exception as error:      # noqa: BLE001
                return self._send(
                    500, f"Panel could not be built: {error}", "text/plain"
                )

            self._send(200, page, "text/html; charset=utf-8")

        def do_POST(self):     # noqa: N802
            touch()

            # The body is read before any answer: closing a connection
            # with unread data makes Windows abort it (the client then
            # sees no answer at all).
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1

            if not 0 < length <= MAX_BODY_BYTES:
                self.close_connection = True
                return self._json(400, {"error": "bad length"})

            body = self.rfile.read(length)

            if not self._host_ok():
                return self._json(403, {"error": "forbidden"})

            if self.path != "/api/hidden":
                return self._json(404, {"error": "not found"})

            if not hmac.compare_digest(
                self.headers.get("X-Panel-Token", ""), token
            ):
                return self._json(403, {"error": "forbidden"})

            if not self.headers.get("Content-Type", "").startswith(
                "application/json"
            ):
                return self._json(415, {"error": "json expected"})

            try:
                ids, hidden = parse_hide_request(body)
            except ValueError as error:
                return self._json(400, {"error": str(error)})

            if hidden:
                changed = db_manager.set_hidden(ids)
            else:
                changed = main.restore_with_copies(ids)
            self._json(200, {"changed": changed})

    return PanelHandler


def port_in_use(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        return probe.connect_ex((HOST, port)) == 0


def serve(port=DEFAULT_PORT, open_browser=True, idle_minutes=IDLE_MINUTES):
    url = f"http://{HOST}:{port}/"

    if port_in_use(port):
        # Already running (another click on the shortcut).
        if open_browser:
            webbrowser.open(url)
        return 0

    db_manager.initialize_database()

    last_request = [time.monotonic()]

    def touch():
        last_request[0] = time.monotonic()

    token = secrets.token_urlsafe(32)
    server = ThreadingHTTPServer(
        (HOST, port), make_handler(token, port, touch)
    )

    def stop_when_idle():
        while True:
            time.sleep(30)
            if time.monotonic() - last_request[0] > idle_minutes * 60:
                server.shutdown()
                return

    threading.Thread(target=stop_when_idle, daemon=True).start()

    if open_browser:
        webbrowser.open(url)

    try:
        server.serve_forever()
    finally:
        server.server_close()

    return 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--no-browser", action="store_true",
        help="do not open the browser"
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args()
    sys.exit(serve(args.port, open_browser=not args.no_browser))
