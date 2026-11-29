# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Philipp Schein
"""The app window: GTK 4 and libadwaita around a WebKit view of the panel page.

Importing this module raises ImportError or ValueError when GTK 4, libadwaita or WebKitGTK 6.0
isn't installed; main.py then opens the panel in the web browser instead.
"""

import signal
import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("WebKit", "6.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, WebKit  # noqa: E402

from .camera import Camera, ToolError, find_tool  # noqa: E402
from .server import PanelServer  # noqa: E402

APP_ID = "local.C200Controls"  # Also the name of the .desktop file and the icon.
APP_NAME = "C200 Controls"


class PanelApp(Adw.Application):
    """A single-instance app: launching it again brings the open window back."""

    def __init__(self, args):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.args = args
        self.window = None
        self.server = None
        self._told_about_background = False
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: self.quit())
        self.add_action(quit_action)
        self.set_accels_for_action("app.quit", ["<Control>q"])

    def do_activate(self):
        if self.window is not None:  # A second launch lands here, in the first instance.
            self.window.present()
            return
        header = Adw.HeaderBar(title_widget=Adw.WindowTitle(title=APP_NAME, subtitle=self.args.device))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(header)
        self.window = Adw.ApplicationWindow(application=self, title=APP_NAME, icon_name=APP_ID,
                                            default_width=1180, default_height=820, content=box)
        self.window.connect("close-request", self._on_close_request)

        try:
            self.server = PanelServer(0, Camera(find_tool(self.args.tool), self.args.device))
        except (OSError, ToolError) as e:
            box.append(Adw.StatusPage(icon_name="camera-disabled-symbolic", title="Can't start",
                                      description=str(e), vexpand=True))
            self.window.present()
            return
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.server.background.on_stopped = lambda: GLib.idle_add(self._on_engine_stopped)

        webview = _make_webview()
        webview.set_vexpand(True)
        box.append(webview)
        menu = Gio.Menu()
        menu.append("Quit", "app.quit")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu"))
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Re-read camera settings")
        refresh.connect("clicked", lambda _: webview.evaluate_javascript(
            "c200.refresh()", -1, None, None, None, None, None))
        header.pack_end(refresh)

        # app hides the page's own header (the window has one); preview starts the live preview.
        page = {"app": 1} if self.args.no_preview else {"app": 1, "preview": 1}
        webview.load_uri(self.server.page_url(**page))
        self.window.present()
        webview.grab_focus()

    def do_shutdown(self):
        if self.server is not None:
            self.server.background.on_stopped = None
            self.server.release_camera()
            self.server.shutdown()
            self.server.server_close()
        Adw.Application.do_shutdown(self)

    def _on_close_request(self, window):
        # Like NV Broadcast: closing the window keeps a running virtual camera going.
        if self.server is None or not self.server.background.active:
            return False
        window.set_visible(False)
        if not self._told_about_background:
            note = Gio.Notification.new("The virtual camera is still on")
            note.set_body("C200 Controls keeps running in the background. Open it again to turn the camera off.")
            note.add_button("Quit", "app.quit")
            self.send_notification("background", note)
            self._told_about_background = True
        return True

    def _on_engine_stopped(self):
        # With the window hidden, there's nothing left to do once the engine stops.
        if self.window is not None and not self.window.get_visible():
            self.quit()
        return GLib.SOURCE_REMOVE


def _make_webview() -> WebKit.WebView:
    """A WebView for the panel page. The preview comes from the panel's own server, so it needs no permissions."""
    webview = WebKit.WebView()
    background = Gdk.RGBA()
    background.parse("transparent")
    webview.set_background_color(background)
    webview.connect("permission-request", lambda _view, request: request.deny() or True)
    webview.connect("context-menu", lambda *_: True)  # No "Reload"/"Back" menu in an app window.
    return webview


def run(args) -> int:
    GLib.set_prgname(APP_ID)  # Matches StartupWMClass in the .desktop file, so the dock shows the right icon.
    GLib.set_application_name(APP_NAME)
    app = PanelApp(args)
    # Quit cleanly, stopping the preview and the engine, on Ctrl+C or at logout.
    for signum in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signum, lambda: app.quit() or GLib.SOURCE_REMOVE)
    return app.run([sys.argv[0]])
