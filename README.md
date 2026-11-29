# C200 Controls

A Linux desktop control panel for the **Anker PowerConf C200** webcam (USB `291a:3369`).
It gives the camera's vendor-specific settings (field of view, HDR, mirror, anti-flicker) and its
standard UVC settings (image, exposure, white balance, focus, zoom, pan and tilt) one window with a live preview.

This is a working prototype. [Next](#next) describes the library it is meant to lead to.

![C200 Controls with the live preview turned off](docs/screenshot.png)

## Why

For many webcams, the vendor's control app exists only for Windows and macOS. The C200 works on Linux
as a standard UVC camera, but its vendor features, such as the field-of-view presets and HDR, need extra
tools there.

## Next

The plan is an open library for webcam controls on Linux and Windows (working title: OpenCamKit):

- **Device descriptions as data files:** one TOML file per camera model with its USB ID, the extension
  unit's GUID, the selectors, the payload format and the value ranges. Most cameras won't need new code.
- **Backends:** on Linux, V4L2 for standard controls and the uvcvideo driver's extension-unit interface
  (`UVCIOC_CTRL_QUERY`) for vendor controls; on Windows, Media Foundation and Kernel Streaming
  (`IKsControl`). No extra drivers, admin rights or network access.
- **Interfaces:** written in Rust, usable through a C interface (cbindgen), plus a command-line tool
  and a small desktop app with profiles that reuses this prototype's web interface, without its
  local web server.
- **Adding cameras:** known commands taken over as protocol knowledge with credit, not as code, from
  projects such as cameractrls, meet4k and anker-powerconf-c200-linux-tools, a tool that turns USB
  captures of vendor software into draft device files, and a test setup that replays recorded device
  answers, so contributions can be checked without the camera.

The [C200 vs. C310 experiment](#experiments) shows why the descriptions have to be per model: both
cameras use the same extension-unit GUID and the same field-of-view payload layout, but the C200's
payloads are 60 bytes long and the C310's 7, and the Linux driver rejects a request with the wrong
length. Recognizing a camera by its GUID alone is not enough.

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
- The window and the browser both show the same page from the local server, on a random port.
  Without GTK 4/WebKitGTK, or with `--browser`, it opens in the default browser.
- The preview is `gst-launch-1.0 v4l2src ! image/jpeg ! multipartmux`, shown as an MJPEG image.
- The server only listens on localhost and protects the camera in two ways:
  - Every `/api` request needs a random token (256 bits) that the server makes at each start and
    passes only to the page, in the URL the window or browser opens. Other local processes, other
    users on the same computer and sandboxed apps with network access can neither watch the
    preview nor change settings.
  - It checks the `Host` and `Origin` headers and only accepts JSON requests and binary image
    uploads, which browsers won't send from other websites without permission. So web pages can't
    send it commands either.

  The API is listed at the top of `c200ui/server.py`.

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
   `--port N` (a fixed port instead of a random one) and `--no-browser` (browser mode; prints the URL with
   its token instead of opening it), and `--tool PATH` if the CLI isn't on your `PATH`.

3. Optional: install it as a desktop app with a menu entry and icon. Run this from the repository,
   which stays where it is; the `c200-ui` command links back to it:

   ```bash
   ln -sf "$PWD/c200-ui.py" ~/.local/bin/c200-ui
   install -Dm644 local.C200Controls.desktop ~/.local/share/applications/local.C200Controls.desktop
   install -Dm644 local.C200Controls.svg ~/.local/share/icons/hicolor/scalable/apps/local.C200Controls.svg
   ```

   The menu entry runs `c200-ui`, so `~/.local/bin` must be on your `PATH` (it is by default on Debian and Ubuntu).

The unit tests need no camera: `python3 -m unittest`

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
(`291a:3367`) through a UVC extension unit. The C200 side was measured with
[`tools/xu_probe.py`](tools/xu_probe.py), which only sends GET_INFO, GET_LEN and GET_CUR, never SET_CUR.
Its [raw output for a C200 with firmware 1.05](docs/experiments/xu-probe-c200-fw1.05-2026-11-29.txt)
notes the date, kernel and distribution. To repeat it:

```bash
python3 tools/xu_probe.py --device /dev/video0 --try-length 7
```

| | AnkerWork C310 (cameractrls) | PowerConf C200 (measured) |
| --- | --- | --- |
| Extension unit GUID | `41769ea2-04de-e347-8b2b-f4341aff003b` | identical (unit ID 6) |
| Field of view | selector `0x10`, 7 bytes; 78° = `00 01 4e 00 00 00 00` | selector `0x10`, **60 bytes**; at 78° the value `4e` is at byte 2, as on the C310 |
| Mirror / HDR | `0x11` / `0x13`, 1 byte | `0x11` / `0x13`, 60 bytes |
| Face focus (`0x1b`) | yes | not advertised |

**Same GUID and payload layout, different length.** The `uvcvideo` driver rejects a query whose size
doesn't match GET_LEN (`ENOBUFS`, the `--try-length 7` lines in the raw output), so cameractrls' C310
code can't drive a C200 as-is. A shared library has to read GET_LEN, or a device database has to store
the length per model.

Open questions: cameractrls labels the C310's FoV values the other way round (`0x41` = 95°) from the
C200's CLI (65 = narrow); byte 1 of the C200's FoV value read `01` on 24 Nov 2026 but `00` in the raw
output, with the same field of view; what selectors `0x0d`, `0x0f` and `0x16` do (all three read `01`);
and whether the C200 supports the C310's auto-framing mode.

<!-- Room for a short paragraph about how the prototype was built (to be written by the author). -->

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
