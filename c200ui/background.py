# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Philipp Schein
"""Background effects (blur, replace, remove) and the virtual camera that carries them.

The effects need ONNX Runtime and OpenCV, which the panel itself doesn't depend on. They reuse
what NV Broadcast for Linux installs: its Python environment, its RobustVideoMatting models,
its background images and its v4l2loopback virtual camera.

engine.py does the video work in a child process running under that Python. This module decides
whether the effects are available, keeps their settings, starts and stops the engine, sends it
settings changes, and relays its status and preview frames to the server.
"""

import hashlib
import json
import os
import re
import subprocess
import threading
import tomllib

from .preview import CameraPreview

# Where things live.
CONFIG_DIR = os.path.expanduser("~/.config/c200-ui")
SETTINGS_FILE = os.path.join(CONFIG_DIR, "background.json")
USER_IMAGES_DIR = os.path.join(CONFIG_DIR, "backgrounds")
ENGINE_LOG = os.path.expanduser("~/.cache/c200-ui/background-engine.log")
NVB_CONFIG = os.path.expanduser("~/.config/nvbroadcast/config.toml")
NVB_IMAGES_DIR = "/opt/nvbroadcast/.venv/share/nvbroadcast/backgrounds"
# Interpreters that have ONNX Runtime and OpenCV; the first one that exists is used.
RUNTIMES = [os.path.expanduser("~/.local/share/c200-ui/venv/bin/python"), "/opt/nvbroadcast/.venv/bin/python"]
MODEL_DIRS = [os.path.expanduser("~/.local/share/c200-ui/models"), os.path.expanduser("~/.cache/nvbroadcast/models")]

# SHA-256 of the RobustVideoMatting v1.0.0 release files (the same pins NV Broadcast uses).
RVM_SHA256 = {
    "rvm_mobilenetv3_fp32.onnx": "88d4531297118f595bf2fd60f6f566aec2e559393802d1f436c380f0cbbd2828",
    "rvm_resnet50_fp32.onnx": "25db300fcb6ee27f941a1b52c97856e8d1f13c7f35817f81a612f89af0e8a85c",
}
# quality -> (model file, RVM downsample ratio, label). On an RTX 2070 at 720p: ~13, ~18 and ~21 ms per frame.
QUALITIES = {
    "fast": ("rvm_mobilenetv3_fp32.onnx", 0.375, "MobileNetV3"),
    "balanced": ("rvm_mobilenetv3_fp32.onnx", 0.5, "MobileNetV3"),
    "best": ("rvm_resnet50_fp32.onnx", 0.375, "ResNet50"),
}

MODES = ("off", "blur", "replace", "remove")
DEFAULT_SETTINGS = {
    "enabled": False,  # Whether the virtual camera (and so the engine) is on.
    "mode": "blur",
    "quality": "best",
    "blur": 0.25,  # 0..1
    "dim": 0.35,  # 0..1
    "image": "",  # A key from list_images(), for "replace".
    "color": "#00b140",  # For "remove".
}

# The engine's messages on stdout: one type byte, a 4-byte big-endian length, then the payload.
STATUS_MESSAGE = b"S"  # a JSON status object
JPEG_MESSAGE = b"J"  # a preview frame

# The engine runs under `python -I`, which leaves this package off sys.path, so its folder is passed in.
_PACKAGE_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ENGINE_BOOTSTRAP = "import sys; sys.path.insert(0, sys.argv[1]); from c200ui.engine import main; sys.exit(main())"

_IMAGE_SIGNATURES = {b"\x89PNG": ".png", b"\xff\xd8\xff": ".jpg", b"RIFF": ".webp"}
_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")


# --- Models and the virtual camera ------------------------------------------------------------

def find_model(filename: str) -> str | None:
    """Return the path of a cached model whose SHA-256 matches its pin, or None."""
    for directory in MODEL_DIRS:
        path = os.path.join(directory, filename)
        if not os.path.isfile(path):
            continue
        digest = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                digest.update(chunk)
        if digest.hexdigest() == RVM_SHA256[filename]:
            return path
    return None


def find_vcam() -> tuple[str | None, str | None]:
    """Return (device, name) of the first v4l2loopback device; they live under /sys/devices/virtual."""
    base = "/sys/class/video4linux"
    try:
        names = sorted(os.listdir(base), key=lambda n: int(n[5:]) if n[5:].isdigit() else 1 << 20)
    except OSError:
        return None, None
    for name in names:
        if "/virtual/" in os.path.realpath(os.path.join(base, name)):
            try:
                with open(os.path.join(base, name, "name")) as f:
                    label = f.read().strip()
            except OSError:
                label = name
            return f"/dev/{name}", label
    return None, None


# --- Replacement images -----------------------------------------------------------------------
# Images are named by keys like "nvb:studio_bg.png" or "user:img-1a2b3c4d5e6f.png", never by
# path, so the page can only ever pick from this list.

def list_images() -> list[dict]:
    """The images to offer: NV Broadcast's bundled ones, then the user's own."""
    images = []
    for prefix, directory in (("nvb", NVB_IMAGES_DIR), ("user", USER_IMAGES_DIR)):
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        for name in names:
            stem, ext = os.path.splitext(name)
            if ext.lower() not in _IMAGE_EXTENSIONS or (prefix == "nvb" and stem.startswith("test")):
                continue
            label = "Your image" if prefix == "user" else stem.replace("_", " ")
            images.append({"key": f"{prefix}:{name}", "label": label})
    return images


def image_path(key: str) -> str | None:
    """The file behind an image key, or None if the key isn't one of list_images()."""
    if not any(image["key"] == key for image in list_images()):
        return None
    prefix, name = key.split(":", 1)
    return os.path.join(NVB_IMAGES_DIR if prefix == "nvb" else USER_IMAGES_DIR, name)


def save_image(data: bytes) -> str:
    """Store an uploaded PNG, JPEG or WebP image and return its key."""
    ext = next((e for signature, e in _IMAGE_SIGNATURES.items() if data.startswith(signature)), None)
    if ext is None or (ext == ".webp" and data[8:12] != b"WEBP"):
        raise ValueError("Use a PNG, JPEG or WebP image.")
    os.makedirs(USER_IMAGES_DIR, exist_ok=True)
    name = f"img-{hashlib.sha256(data).hexdigest()[:12]}{ext}"
    path = os.path.join(USER_IMAGES_DIR, name)
    with open(path + ".tmp", "wb") as f:
        f.write(data)
    os.replace(path + ".tmp", path)
    return f"user:{name}"


# --- Settings ---------------------------------------------------------------------------------

def validate(changes: dict, strict: bool = True) -> dict:
    """Return the valid settings in `changes`. With `strict`, a bad key or value raises ValueError."""
    if not isinstance(changes, dict):
        raise ValueError("expected an object")
    clean = {}
    for key, value in changes.items():
        number = isinstance(value, (int, float)) and not isinstance(value, bool)
        if key == "enabled" and isinstance(value, bool):
            clean[key] = value
        elif key == "mode" and value in MODES:
            clean[key] = value
        elif key == "quality" and value in QUALITIES:
            clean[key] = value
        elif key in ("blur", "dim") and number and 0 <= value <= 1:
            clean[key] = float(value)
        elif key == "color" and isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value):
            clean[key] = value.lower()
        elif key == "image" and isinstance(value, str) and (value == "" or image_path(value)):
            clean[key] = value
        elif strict:
            raise ValueError(f"invalid background setting {key!r}")
    return clean


def load_settings() -> dict:
    """The saved settings. The first time, start from the user's NV Broadcast choices."""
    settings = dict(DEFAULT_SETTINGS)
    settings.update(_nvbroadcast_settings())
    try:
        with open(SETTINGS_FILE) as f:
            settings.update(validate(json.load(f), strict=False))
    except (OSError, ValueError):
        pass
    return settings


def save_settings(settings: dict) -> None:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(SETTINGS_FILE + ".tmp", "w") as f:
        json.dump(settings, f, indent=2)
    os.replace(SETTINGS_FILE + ".tmp", SETTINGS_FILE)


def _nvbroadcast_settings() -> dict:
    """The background choices in NV Broadcast's config, translated to ours."""
    try:
        with open(NVB_CONFIG, "rb") as f:
            video = tomllib.load(f).get("video", {})
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    settings = {}
    if video.get("background_mode") in MODES:
        settings["mode"] = video["background_mode"] if video.get("background_removal", True) else "off"
    settings["quality"] = {"performance": "fast", "balanced": "balanced"}.get(video.get("quality_preset"), "best")
    for ours, theirs in (("blur", "blur_intensity"), ("dim", "blur_dim")):
        value = video.get(theirs)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            settings[ours] = min(1.0, max(0.0, float(value)))
    image = video.get("background_image")
    if isinstance(image, str) and os.path.dirname(image) == NVB_IMAGES_DIR:
        settings["image"] = "nvb:" + os.path.basename(image)
    return settings


# --- The engine process -----------------------------------------------------------------------

class BackgroundEffects:
    """Runs the engine while the virtual camera is on, and keeps the page's view of it current.

    At startup, availability is checked on a background thread, and the engine starts if the
    virtual camera was on last time. After that, update() applies the page's changes and stop()
    ends the engine. While the engine runs it has the camera to itself, so the plain preview is
    stopped first and preview_frames() streams the engine's output instead.
    """

    def __init__(self, device: str, preview: CameraPreview):
        self.device = device
        self.preview = preview
        self.vcam, self.vcam_name = find_vcam()
        self.runtime = next((p for p in RUNTIMES if os.access(p, os.X_OK)), None)
        self.available = None  # None until the availability check has run.
        self.reason = ""  # Why the effects aren't available.
        self.settings = load_settings()
        self.status = {"state": "off"}  # The engine's latest status report.
        self.on_stopped = None  # Called (on another thread) whenever the engine exits.
        self._proc = None
        self._lock = threading.RLock()
        # The engine's latest preview JPEG, and how many pages are watching it.
        self._frame = None
        self._frame_id = 0
        self._frame_cond = threading.Condition()
        self._viewers = 0
        self._preview_epoch = 0
        threading.Thread(target=self._check_availability, daemon=True).start()

    @property
    def active(self) -> bool:
        """Whether the engine process is running (starting up counts)."""
        return self._proc is not None and self._proc.poll() is None

    def describe(self) -> dict:
        """Everything the page's Background card shows."""
        with self._lock:
            return {"available": self.available, "reason": self.reason, "vcam": self.vcam,
                    "vcamName": self.vcam_name, "active": self.active, "settings": dict(self.settings),
                    "status": dict(self.status), "images": list_images()}

    def update(self, changes: dict) -> dict:
        """Apply and save settings from the page, starting or stopping the engine as needed."""
        with self._lock:
            clean = validate(changes)
            if clean.get("enabled") and not self.available:
                clean["enabled"] = False
            self.settings.update(clean)
            save_settings(self.settings)
            if clean.get("enabled"):
                self.start()
            elif self.active and "enabled" not in clean:
                self._send_to_engine(self._engine_settings())
        if clean.get("enabled") is False:
            self.stop()  # Outside the lock: waiting for the engine to exit can take a moment.
        return self.describe()

    def start(self) -> None:
        with self._lock:
            if self.active or not self.available:
                return
            self.preview.stop_all()  # The engine needs the camera to itself.
            os.makedirs(os.path.dirname(ENGINE_LOG), exist_ok=True)
            with open(ENGINE_LOG, "wb") as log:
                self._proc = subprocess.Popen(
                    [self.runtime, "-I", "-c", _ENGINE_BOOTSTRAP, _PACKAGE_PARENT],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)
            self.status = {"state": "starting"}
            self._send_to_engine(self._engine_settings())
            threading.Thread(target=self._relay_engine_output, args=(self._proc,), daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is None:
            return
        proc.c200_stopping = True
        try:
            proc.stdin.close()  # The engine exits when its stdin closes.
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    def preview_frames(self):
        """Yield the engine's preview JPEGs until it stops or end_preview_streams() is called."""
        self._change_viewers(+1)
        try:
            epoch, last_id = self._preview_epoch, -1
            while self.active and self._preview_epoch == epoch:
                with self._frame_cond:
                    self._frame_cond.wait_for(lambda: self._frame_id != last_id, timeout=2)
                    jpeg, frame_id = self._frame, self._frame_id
                if frame_id != last_id:
                    last_id = frame_id
                    if jpeg is not None:
                        yield jpeg
        finally:
            self._change_viewers(-1)

    def end_preview_streams(self) -> None:
        self._preview_epoch += 1

    def _check_availability(self) -> None:
        if not self.runtime:
            reason = "Background effects use NV Broadcast's ONNX Runtime and OpenCV, which weren't found."
        elif not self.vcam:
            reason = "No virtual camera (v4l2loopback device) was found."
        elif not any(os.path.isfile(os.path.join(d, name)) for d in MODEL_DIRS for name in RVM_SHA256):
            reason = "The RVM person-segmentation models weren't found in NV Broadcast's model cache."
        else:
            try:
                probe = subprocess.run([self.runtime, "-I", "-c", "import cv2, onnxruntime"],
                                       capture_output=True, timeout=60)
                reason = "" if probe.returncode == 0 else f"{self.runtime} can't load OpenCV and ONNX Runtime."
            except subprocess.TimeoutExpired:
                reason = "Checking the background runtime timed out."
        with self._lock:
            self.reason = reason
            self.available = not reason
            start = self.available and self.settings["enabled"]
        if start:
            self.start()

    def _engine_settings(self) -> dict:
        s = self.settings
        return {"device": self.device, "vcam": self.vcam, "mode": s["mode"], "quality": s["quality"],
                "blur": s["blur"], "dim": s["dim"], "color": s["color"],
                "image": image_path(s["image"]) or "", "preview": self._viewers > 0}

    def _send_to_engine(self, message: dict) -> None:
        proc = self._proc
        if proc is None:
            return
        try:
            proc.stdin.write((json.dumps(message) + "\n").encode())
            proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def _change_viewers(self, delta: int) -> None:
        """Count the pages watching the preview; the engine only encodes JPEGs while there are some."""
        with self._lock:
            self._viewers += delta
            if (delta > 0 and self._viewers == 1) or (delta < 0 and self._viewers == 0):
                self._send_to_engine({"preview": self._viewers > 0})

    def _relay_engine_output(self, proc: subprocess.Popen) -> None:
        """Read the engine's messages until it exits, then record how it ended."""
        try:
            while True:
                head = proc.stdout.read(5)
                if len(head) < 5:
                    break
                size = int.from_bytes(head[1:], "big")
                payload = proc.stdout.read(size)
                if len(payload) < size:
                    break
                if head[:1] == STATUS_MESSAGE:
                    status = json.loads(payload)
                    with self._lock:
                        if self._proc is proc:
                            self.status = status
                elif head[:1] == JPEG_MESSAGE:
                    with self._frame_cond:
                        self._frame = payload
                        self._frame_id += 1
                        self._frame_cond.notify_all()
        except (OSError, ValueError):
            pass
        code = proc.wait()

        with self._lock:
            replaced = self._proc not in (None, proc)  # A newer engine already runs; leave its state alone.
            if self._proc is proc:
                self._proc = None
            if not replaced:
                if self.status.get("state") == "error":
                    pass  # The engine said what went wrong.
                elif getattr(proc, "c200_stopping", False):
                    self.status = {"state": "off"}
                else:
                    self.status = {"state": "error",
                                   "error": f"The background engine stopped unexpectedly (exit code {code}). "
                                            f"Details are in {ENGINE_LOG}."}
                if self.status["state"] == "error" and self.settings["enabled"]:
                    self.settings["enabled"] = False  # Don't retry on the next start; the user can.
                    save_settings(self.settings)
        with self._frame_cond:
            self._frame = None
            self._frame_id += 1
            self._frame_cond.notify_all()  # Wakes preview streams so they notice the engine is gone.
        if self.on_stopped and not replaced:
            self.on_stopped()
