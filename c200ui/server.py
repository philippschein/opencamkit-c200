# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Philipp Schein
"""The panel's local web server: the page in web/, and a small JSON API for it.

It only listens on 127.0.0.1, and checks every request before doing anything:

- Every /api route needs the random token the server makes at each start (`?token=` in the URL).
  Only the page gets it, through the URL the window or browser opens, so other local processes,
  other users on the same computer and sandboxed apps can neither watch the camera nor change it.
- The Host header must name this server (against DNS rebinding).
- POST requests must come from this page and carry a JSON or binary body. Browsers only send
  those from other websites after a CORS preflight, which this server never answers.

The page's own files (web/) need no token: they hold nothing private.

API (all JSON unless noted; every route needs ?token=):
    GET  /api/ping                   identifies a running panel
    GET  /api/state                  every camera control with its value and range
    POST /api/set                    {"name", "value"}: set a control
    GET  /api/preview.mjpg           the live preview (multipart MJPEG)
    GET  /api/preview-error          why the last preview didn't start
    POST /api/preview/stop           end all previews, freeing the camera
    GET  /api/background             the Background card's state
    POST /api/background             change background settings
    GET  /api/background/image?key=  a replacement image (image data)
    POST /api/background/upload      add a replacement image (binary body)
"""

import contextlib
import hmac
import json
import os
import secrets
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .background import BackgroundEffects, image_path, save_image
from .camera import Camera, ToolError
from .preview import BOUNDARY, CHUNK_SIZE, CameraPreview, PreviewError

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
MAX_JSON_BODY = 4096
MAX_UPLOAD = 25 << 20


def _web_files() -> dict:
    """Map URL paths to the page's files. Only these files are ever served."""
    files = {}
    for folder, _, names in os.walk(WEB_DIR):
        for name in names:
            path = os.path.join(folder, name)
            files["/" + os.path.relpath(path, WEB_DIR).replace(os.sep, "/")] = path
    files["/"] = files["/index.html"]
    return files


class PanelServer(ThreadingHTTPServer):
    """The server, bound to 127.0.0.1:`port` (0 picks a free port), and what its requests act on."""

    def __init__(self, port: int, camera: Camera):
        super().__init__(("127.0.0.1", port), RequestHandler)  # Raises OSError if the port is taken.
        port = self.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}/"
        self.token = secrets.token_urlsafe(32)  # 256 random bits, new at every start
        self.allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.allowed_origins = {f"http://{host}" for host in self.allowed_hosts}
        self.web_files = _web_files()
        self.camera = camera
        self.preview = CameraPreview(camera.device)
        self.background = BackgroundEffects(camera.device, self.preview)

    def page_url(self, **params) -> str:
        """The page's address with the token, plus any page parameters (app=1, preview=1)."""
        return self.base_url + "?" + urllib.parse.urlencode({"token": self.token, **params})

    def release_camera(self) -> None:
        """Stop the background engine and any preview."""
        self.background.stop()
        self.preview.stop_all()


class RequestHandler(BaseHTTPRequestHandler):
    server: PanelServer

    GET_ROUTES = {
        "/api/ping": "_get_ping",
        "/api/state": "_get_state",
        "/api/preview.mjpg": "_get_preview",
        "/api/preview-error": "_get_preview_error",
        "/api/background": "_get_background",
        "/api/background/image": "_get_background_image",
    }
    POST_ROUTES = {
        "/api/set": "_post_set",
        "/api/preview/stop": "_post_preview_stop",
        "/api/background": "_post_background",
    }
    UPLOAD_ROUTE = "/api/background/upload"

    def log_message(self, format, *args):
        pass  # No request log on the terminal.

    # --- Dispatch ---

    def do_GET(self):
        if not self._host_allowed():
            return self._send_json(403, {"error": "forbidden"})
        if self._path.startswith("/api/") and not self._token_valid():
            return self._send_json(403, {"error": "forbidden"})
        if self._path in self.server.web_files:
            return self._send_web_file(self.server.web_files[self._path])
        handler = self.GET_ROUTES.get(self._path)
        if handler is None:
            return self._send_json(404, {"error": "not found"})
        getattr(self, handler)()

    def do_POST(self):
        upload = self._path == self.UPLOAD_ROUTE
        expected_type = "application/octet-stream" if upload else "application/json"
        if not (self._host_allowed() and self._token_valid() and self._origin_allowed()
                and self._content_type() == expected_type):
            return self._send_json(403, {"error": "forbidden"})
        length = self._content_length()
        if length is None:
            return self._send_json(400, {"error": "invalid Content-Length"})
        if length > (MAX_UPLOAD if upload else MAX_JSON_BODY):
            return self._send_json(413, {"error": "request too large"})
        body = self.rfile.read(length)
        try:
            if upload:
                return self._send_json(200, {"key": save_image(body)})
            data = json.loads(body or b"{}")
            handler = self.POST_ROUTES.get(self._path)
            if handler is None:
                return self._send_json(404, {"error": "not found"})
            getattr(self, handler)(data)
        except (ValueError, AttributeError) as e:
            self._send_json(400, {"error": str(e)})
        except (ToolError, OSError) as e:
            self._send_json(500, {"error": str(e)})

    # --- Camera controls ---

    def _get_ping(self):
        self._send_json(200, {"app": "c200-ui"})

    def _get_state(self):
        try:
            self._send_json(200, self.server.camera.state())
        except OSError as e:
            self._send_json(500, {"error": str(e)})

    def _post_set(self, data):
        name = data.get("name")
        self._send_json(200, {"name": name, "value": self.server.camera.set(name, data.get("value"))})

    # --- Live preview ---

    def _get_preview(self):
        if self.server.background.active:
            self._stream_engine_output()
        else:
            self._stream_camera()

    def _stream_camera(self):
        preview = self.server.preview
        try:
            proc = preview.start()
        except (OSError, PreviewError) as e:
            preview.error = str(e)
            return self._send_json(503, {"error": str(e)})
        try:
            first = preview.first_chunk(proc)
            self._start_multipart()
            self.wfile.write(first)  # gst-launch already writes the multipart framing.
            while chunk := proc.stdout.read1(CHUNK_SIZE):
                self.wfile.write(chunk)
        except PreviewError as e:
            self._send_json(503, {"error": str(e)})
        except (OSError, ValueError):
            pass  # The page went away, or a newer preview replaced this one.
        finally:
            preview.close(proc)

    def _stream_engine_output(self):
        """While the background engine owns the camera, show what it sends to the virtual camera."""
        try:
            self._start_multipart()
            with contextlib.closing(self.server.background.preview_frames()) as frames:
                for jpeg in frames:
                    self.wfile.write(f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n"
                                     f"Content-Length: {len(jpeg)}\r\n\r\n".encode() + jpeg + b"\r\n")
        except (OSError, ValueError):
            pass  # The page went away.

    def _get_preview_error(self):
        self._send_json(200, {"error": self.server.preview.error})

    def _post_preview_stop(self, data):
        self.server.preview.stop_all()
        self.server.background.end_preview_streams()
        self._send_json(200, {"stopped": True})

    # --- Background effects ---

    def _get_background(self):
        self._send_json(200, self.server.background.describe())

    def _post_background(self, data):
        self._send_json(200, self.server.background.update(data))

    def _get_background_image(self):
        key = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("key", [""])[0]
        path = image_path(key)  # Only images from the list, never an arbitrary path.
        if path is None:
            return self._send_json(404, {"error": "not found"})
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            return self._send_json(404, {"error": str(e)})
        self._send(200, data, CONTENT_TYPES.get(os.path.splitext(path)[1].lower(), "image/jpeg"),
                   cache="max-age=3600")

    # --- Request checks and responses ---

    @property
    def _path(self) -> str:
        return urllib.parse.urlsplit(self.path).path

    def _host_allowed(self) -> bool:
        # Rejects DNS-rebinding requests that reach this server under another hostname.
        return self.headers.get("Host", "") in self.server.allowed_hosts

    def _token_valid(self) -> bool:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        given = query.get("token", [""])[0]
        return hmac.compare_digest(given.encode(), self.server.token.encode())  # constant time

    def _origin_allowed(self) -> bool:
        origin = self.headers.get("Origin")
        return origin is None or origin in self.server.allowed_origins

    def _content_type(self) -> str:
        return self.headers.get("Content-Type", "").split(";")[0].strip()

    def _content_length(self) -> int | None:
        """The body length, 0 if not given, or None if the header isn't a non-negative number."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        return length if length >= 0 else None

    def _send_web_file(self, path: str):
        with open(path, "rb") as f:
            data = f.read()
        self._send(200, data, CONTENT_TYPES.get(os.path.splitext(path)[1], "application/octet-stream"))

    def _send_json(self, status: int, obj: dict):
        self._send(status, json.dumps(obj).encode(), "application/json")

    def _send(self, status: int, data: bytes, content_type: str, cache: str = "no-store"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")  # Keeps the token out of Referer headers.
        self.end_headers()
        self.wfile.write(data)

    def _start_multipart(self):
        self.send_response(200)
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
