# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Philipp Schein
"""Command-line entry point: open the panel in its own window, or in the web browser."""

import argparse
import sys
import webbrowser

from .camera import TOOL_NAME, Camera, ToolError, find_tool
from .server import PanelServer


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Control panel for the Anker PowerConf C200.")
    parser.add_argument("--device", default="/dev/video0", help="video device node (default: %(default)s)")
    parser.add_argument("--tool", help=f"path to {TOOL_NAME}")
    parser.add_argument("--no-preview", action="store_true", help="don't start the live preview when the window opens")
    parser.add_argument("--browser", action="store_true", help="serve the panel to the default browser instead of a window")
    parser.add_argument("--port", type=int, default=0, help="port for --browser (default: a random free port)")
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
    """Serve the panel and open it in the default browser. The URL carries this start's token."""
    try:
        camera = Camera(find_tool(args.tool), args.device)
        server = PanelServer(args.port, camera)
    except (OSError, ToolError) as e:
        sys.exit(f"c200-ui: {e}")

    url = server.page_url()
    print(f"C200 control panel for {args.device} at {url}  (Ctrl+C to quit)", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.release_camera()
        server.server_close()
