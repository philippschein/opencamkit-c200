# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Philipp Schein
"""Tests for the panel server's request checks (c200ui/server.py). No camera needed."""

import http.client
import json
import os
import stat
import tempfile
import threading
import unittest
import urllib.parse
from unittest import mock

from c200ui import background
from c200ui.camera import Camera
from c200ui.server import PanelServer
from tests.test_camera import FAKE_CLI

GET_ROUTES = ["/api/ping", "/api/state", "/api/preview.mjpg", "/api/preview-error",
              "/api/background", "/api/background/image?key=nvb:studio_bg.png"]


class ServerChecksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.tool = os.path.join(cls.folder.name, "anker-powerconf-c200-linux-tools")
        with open(cls.tool, "w") as f:
            f.write(FAKE_CLI)
        os.chmod(cls.tool, stat.S_IRWXU)
        cls.server = cls.start_server()
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.folder.cleanup()

    @classmethod
    def start_server(cls):
        # Without a background runtime the effects stay unavailable, so no engine can start here.
        with mock.patch.object(background, "RUNTIMES", []):
            return PanelServer(0, Camera(cls.tool, "/dev/null"))

    def request(self, method, path, token=True, body=None, headers=None):
        """Send a request; token=True adds the right token, a string adds that one, None adds none."""
        if token is not None:
            path += ("&" if "?" in path else "?") + "token=" + (self.server.token if token is True else token)
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request(method, path, body=body, headers={"Host": f"127.0.0.1:{self.port}", **(headers or {})})
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, data

    def post_json(self, path, data, **kwargs):
        return self.request("POST", path, body=json.dumps(data), headers={"Content-Type": "application/json"}, **kwargs)

    def test_api_routes_refuse_requests_without_the_token(self):
        for path in GET_ROUTES:
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path, token=None)[0], 403)

    def test_api_routes_refuse_a_wrong_token(self):
        wrong = "x" * len(self.server.token)
        for path in GET_ROUTES:
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path, token=wrong)[0], 403)

    def test_post_without_origin_needs_the_token(self):
        # A local process can leave out the Origin header; the token still stops it.
        self.assertEqual(self.post_json("/api/set", {"name": "hdr", "value": True}, token=None)[0], 403)
        status, data = self.post_json("/api/set", {"name": "hdr", "value": True})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data), {"name": "hdr", "value": True})

    def test_right_token_gives_access(self):
        status, data = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertIn("fov", [c["name"] for c in json.loads(data)["controls"]])

    def test_wrong_host_is_refused_even_with_the_token(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request("GET", f"/api/ping?token={self.server.token}", headers={"Host": "evil.example"})
        self.assertEqual(connection.getresponse().status, 403)
        connection.close()

    def test_page_files_need_no_token(self):
        for path in ("/", "/style.css", "/js/util.js"):
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path, token=None)[0], 200)

    def test_page_url_carries_the_token_and_page_parameters(self):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.server.page_url(app=1, preview=1)).query)
        self.assertEqual(query, {"token": [self.server.token], "app": ["1"], "preview": ["1"]})

    def test_every_start_gets_a_new_token(self):
        other = self.start_server()
        try:
            self.assertNotEqual(other.token, self.server.token)
            self.assertGreaterEqual(len(self.server.token), 43)  # 32 random bytes in URL-safe base64
        finally:
            other.server_close()

    def test_malformed_content_length_is_a_bad_request(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.putrequest("POST", f"/api/background?token={self.server.token}", skip_host=True)
        connection.putheader("Host", f"127.0.0.1:{self.port}")
        connection.putheader("Content-Type", "application/json")
        connection.putheader("Content-Length", "abc")
        connection.endheaders()
        self.assertEqual(connection.getresponse().status, 400)
        connection.close()


if __name__ == "__main__":
    unittest.main()
