# C200 Controls

A Linux desktop control panel for the **Anker PowerConf C200** webcam (USB `291a:3369`).
It gives the camera's vendor-specific settings (field of view, HDR, mirror, anti-flicker) and its
standard UVC settings (image, exposure, white balance, focus, zoom, pan and tilt) one window with a live preview.

This is a working prototype. The experiments below feed into a planned cross-device library and
device database for vendor-specific webcam controls (working title: OpenCamKit).

![C200 Controls with the live preview turned off](docs/screenshot.png)

## Built on anker-powerconf-c200-linux-tools

All camera access goes through
**[anker-powerconf-c200-linux-tools](https://github.com/erans/anker-powerconf-c200-linux-tools)**
by Eran Sandler (MIT License), which reverse-engineered the C200's vendor controls.
This repository contains none of its code: the panel runs the CLI's `get`, `set` and `list-controls`
commands for every read and write. Many thanks to its author.

## Features

| Area | Controls | How the CLI reaches the camera |
| --- | --- | --- |
| Framing | Field of view presets 65° / 78° / 95°, zoom, pan, tilt (digital), on-screen D-pad and keyboard shortcuts | FoV: UVC extension unit 6, selector `0x10`. Zoom/pan/tilt: standard V4L2 controls |
| Image | Brightness, contrast, saturation, sharpness, gamma, hue, HDR | HDR: extension unit selector `0x13`. Others: V4L2 |
| Exposure & color | Exposure mode, exposure time, auto white balance, white balance temperature | V4L2 |
| Focus | Autofocus, manual focus | V4L2 |
| Other | Mirror image, power line frequency, anti-flicker (raw value) | Mirror: selector `0x11`. Anti-flicker: selector `0x12`. Power line: V4L2 |

- **Live preview** streamed from the camera (MJPEG 1280×720 through GStreamer), switchable on and off.
- **Reset to default** for every slider; settings changed elsewhere show up within 5 seconds.
- Controls the camera doesn't answer are hidden. The CLI also offers "vertical screen" (selector `0x0a`),
  which the tested firmware (1.05) doesn't advertise.
- Not supported: face focus / auto-framing. Neither the CLI nor this panel implements them; see [Experiments](#experiments).

## How it works

Python 3 with only the standard library and PyGObject, plus a plain HTML/CSS/JavaScript page:

```text
c200-ui.py           launcher
c200ui/
  main.py            command-line options; opens the panel in its own window or in the browser
  window.py          the GTK 4 / libadwaita window, showing the page through WebKitGTK 6.0
  server.py          local web server on 127.0.0.1: serves web/ and a small JSON API
  camera.py          reads and sets controls by running anker-powerconf-c200-linux-tools
  preview.py         live preview, streamed by gst-launch-1.0
  background.py      optional background effects: settings and the engine process
  engine.py          the background engine (runs under an ONNX Runtime/OpenCV interpreter)
  web/
    index.html, style.css
    js/              main.js starts controls.js, framing.js, preview.js and background.js
```

- Every camera read or write runs `anker-powerconf-c200-linux-tools` as a subprocess.
  `v4l2-ctl -L` supplies control ranges and the "inactive" state of automatic controls.
- The window and the browser both show the same page from the local server: a random port for
  the window, 8765 in browser mode. Without GTK 4/WebKitGTK, or with `--browser`, it opens in the default browser.
- The preview is `gst-launch-1.0 v4l2src ! image/jpeg ! multipartmux`, shown as an MJPEG image.
- The server only listens on localhost, checks the `Host` and `Origin` headers, and only accepts
  JSON requests and binary image uploads, which browsers won't send from other websites without permission.
  So web pages can't send it commands. The API is listed at the top of `c200ui/server.py`.

## Running it

Requirements: Linux with the `uvcvideo` driver, Python 3.11 or newer, and on Debian/Ubuntu these packages:

```bash
sudo apt install build-essential python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-webkit-6.0 gstreamer1.0-tools gstreamer1.0-plugins-good v4l-utils
```

1. Build and install the CLI (or use a release binary from its GitHub page):

   ```bash
   git clone https://github.com/erans/anker-powerconf-c200-linux-tools.git
   cd anker-powerconf-c200-linux-tools && make && make test
   install -Dm755 build/anker-powerconf-c200-linux-tools ~/.local/bin/anker-powerconf-c200-linux-tools
   ```

2. Start the panel from this repository:

   ```bash
   python3 c200-ui.py
   ```

   Options: `--device /dev/videoN` (default `/dev/video0`), `--no-preview`, `--browser`,
   `--port N` and `--no-browser` (browser mode), and `--tool PATH` if the CLI isn't on your `PATH`.

3. Optional: install it as a desktop app with a menu entry and icon. Run this from the repository,
   which stays where it is; the `c200-ui` command links back to it:

   ```bash
   ln -sf "$PWD/c200-ui.py" ~/.local/bin/c200-ui
   install -Dm644 local.C200Controls.desktop ~/.local/share/applications/local.C200Controls.desktop
   install -Dm644 local.C200Controls.svg ~/.local/share/icons/hicolor/scalable/apps/local.C200Controls.svg
   ```

   The menu entry runs `c200-ui`, so `~/.local/bin` must be on your `PATH` (it is by default on Debian and Ubuntu).

## Optional: background effects (experimental)

The panel also has an experimental **Background** card: blur, replace or remove the background,
and send the result to a v4l2loopback virtual camera for video calls. It is not part of the core
controls and stays inactive unless these are already installed:

- [NV Broadcast for Linux](https://github.com/Hkshoonya/nvidia-broadcast-linux) (GPL-3.0-or-later).
  Its Python environment under `/opt/nvbroadcast` (ONNX Runtime with CUDA, OpenCV), its v4l2loopback
  device and its background images are reused.
- The [RobustVideoMatting](https://github.com/PeterL1n/RobustVideoMatting) models (GPL-3.0) from NV Broadcast's
  model cache, verified against pinned SHA-256 checksums before use.

Neither is included in this repository. Without them the card explains what is missing and the rest of the panel works as normal.

## Experiments

### C200 vs. AnkerWork C310

[cameractrls](https://github.com/soyersoyer/cameractrls) (LGPL-3.0-or-later) supports the AnkerWork C310
(`291a:3367`) through a UVC extension unit. Read-only tests (GET requests only) on a C200 with firmware 1.05:

| | AnkerWork C310 (cameractrls) | PowerConf C200 (measured) |
| --- | --- | --- |
| Extension unit GUID | `41769ea2-04de-e347-8b2b-f4341aff003b` | identical (unit ID 6) |
| Field of view | selector `0x10`, 7 bytes; 78° = `00 01 4e 00 00 00 00` | selector `0x10`, **60 bytes**; at 78° GET_CUR returns `00 01 4e 00 00 00 00` + 53 zero bytes |
| Mirror / HDR | `0x11` / `0x13`, 1 byte | `0x11` / `0x13`, 60 bytes |
| Face focus (`0x1b`) | yes | not advertised |

**Same GUID and payload format, different length.** The `uvcvideo` driver rejects a query whose size
doesn't match GET_LEN (`ENOBUFS`), so cameractrls' C310 code can't drive a C200 as-is. A shared library
has to read GET_LEN, or a device database has to store the length per model.

Open questions: cameractrls labels the C310's FoV values the other way round (`0x41` = 95°) from the
C200's CLI (65 = narrow); what selectors `0x0d`, `0x0f` and `0x16` do; and whether the C200 supports
the C310's auto-framing mode.

## Made with AI assistance

This project was made with the help of AI: [Claude](https://claude.ai) by Anthropic, through Claude Code,
helped write the code and the documentation and run the experiments.

## License

Copyright 2026 Philipp Schein. Licensed under the [Apache License, Version 2.0](LICENSE).

Third-party software this project uses but doesn't include:
[anker-powerconf-c200-linux-tools](https://github.com/erans/anker-powerconf-c200-linux-tools) (MIT) and,
for the optional background effects, [NV Broadcast for Linux](https://github.com/Hkshoonya/nvidia-broadcast-linux) (GPL-3.0-or-later)
and [RobustVideoMatting](https://github.com/PeterL1n/RobustVideoMatting) models (GPL-3.0).
The C310 reference values in the Experiments section come from [cameractrls](https://github.com/soyersoyer/cameractrls) (LGPL-3.0-or-later).
