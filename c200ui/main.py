# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Philipp Schein
"""Command-line entry point: open the panel in its own window, or in the web browser."""

import argparse
import errno
import json
import sys
import urllib.request
import webbrowser

from .camera import TOOL_NAME, Camera, ToolError, find_tool
from .server import PanelServer

BROWSER_PORTS_TO_TRY = 10


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Control panel for the Anker PowerConf C200.")
    parser.add_argument("--device", default="/dev/video0", help="video device node (default: %(default)s)")
    parser.add_argument("--tool", help=f"path to {TOOL_NAME}")
    parser.add_argument("--no-preview", action="store_true", help="don't start the live preview when the window opens")
    parser.add_argument("--browser", action="store_true", help="serve the panel to the default browser instead of a window")
    parser.add_argument("--port", type=int, default=8765, help="port for --browser (default: %(default)s)")
    parser.add_argument("--no-browser", action="store_true", help="with --browser: only print the URL")
    return parser.parse_args(argv)


def main() -> None:
    args = parse_args()
    if not args.browser:
        try:
            from . import window
        except (ImportError, ValueError) as e:
            print(f"c200-ui: GTK 4/WebKitGTK not available ({e}); using the browser instead", file=sys.stderr)
        else:
            sys.exit(window.run(args))
    run_in_browser(args)


def run_in_browser(args: argparse.Namespace) -> None:
    """Serve the panel on the first free port from --port on, and open it in the default browser."""
    try:
        camera = Camera(find_tool(args.tool), args.device)
    except (OSError, ToolError) as e:
        sys.exit(f"c200-ui: {e}")

    server = None
    for port in range(args.port, args.port + BROWSER_PORTS_TO_TRY):
        try:
            server = PanelServer(port, camera)
            break
        except OSError as e:
            if e.errno != errno.EADDRINUSE:
                raise
            if _panel_running_on(port):
                url = f"http://127.0.0.1:{port}/"
                print(f"c200-ui is already running at {url}")
                if not args.no_browser:
                    webbrowser.open(url)
                return
    if server is None:
        sys.exit(f"c200-ui: ports {args.port}-{args.port + BROWSER_PORTS_TO_TRY - 1} are all in use")

    print(f"C200 control panel for {args.device} at {server.url}  (Ctrl+C to quit)")
    if not args.no_browser:
        webbrowser.open(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.release_camera()
        server.server_close()


def _panel_running_on(port: int) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # Never through a proxy.
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/ping", timeout=1) as resp:
            return json.load(resp).get("app") == "c200-ui"
    except (OSError, ValueError):
        return False
