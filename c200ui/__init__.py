# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Philipp Schein
"""C200 Controls: a desktop control panel for the Anker PowerConf C200 webcam.

How the pieces fit together:

- main.py        command-line options; opens the panel in its own window or in the web browser
- window.py      the GTK 4 / libadwaita window, a WebKit view of the panel page
- server.py      the local web server: the page in web/ and a small JSON API on 127.0.0.1
- camera.py      reads and sets camera controls through anker-powerconf-c200-linux-tools
- preview.py     the live preview, streamed by gst-launch-1.0
- background.py  background-effect settings, and the engine process that applies them
- engine.py      the background engine itself (runs under an ONNX Runtime/OpenCV interpreter)
"""
