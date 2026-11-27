# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Philipp Schein
"""The background engine: camera -> person matte -> new background -> virtual camera.

Runs as a child process of the panel (started by background.BackgroundEffects), under an
interpreter that has ONNX Runtime and OpenCV. It talks to the panel over its standard streams:

- stdin: settings as JSON lines. The first line holds all settings, later lines only changes.
  When stdin closes, the engine stops.
- stdout: framed messages: a type byte (STATUS_MESSAGE or JPEG_MESSAGE), a 4-byte big-endian
  length, then the payload: a status JSON object about once a second, and preview JPEGs while
  the panel shows the preview.

The person is found with RobustVideoMatting (RVM), and the frame is then blended over the new
background with RVM's alpha matte as the weight.
"""

import fcntl
import json
import os
import struct
import sys
import threading
import time

import cv2
import numpy as np
import onnxruntime as ort

from .background import JPEG_MESSAGE, QUALITIES, STATUS_MESSAGE, find_model

FRAME_SIZE = (1280, 720)
FPS = 30
JPEG_QUALITY = 80
STATUS_INTERVAL = 1.0  # seconds

# For setting the virtual camera's format (see linux/videodev2.h).
VIDIOC_S_FMT = 0xC0D05605  # _IOWR('V', 5, struct v4l2_format), 208 bytes on 64-bit
V4L2_BUF_TYPE_VIDEO_OUTPUT = 2
V4L2_PIX_FMT_YUYV = 0x56595559
V4L2_FIELD_NONE = 1
V4L2_COLORSPACE_SRGB = 8

_EDGE_KERNEL = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))


class EngineError(Exception):
    """A failure to report to the panel. The message is meant for the user."""


class PanelLink:
    """The engine's end of the connection to the panel: settings come in, status and previews go out."""

    def __init__(self):
        self._out = sys.stdout.buffer
        self._out_lock = threading.Lock()
        self._settings = json.loads(sys.stdin.readline() or "{}")
        self._settings_lock = threading.Lock()
        self.closed = threading.Event()  # Set when the panel closes stdin, or goes away.
        threading.Thread(target=self._read_settings, daemon=True).start()

    def settings(self) -> dict:
        with self._settings_lock:
            return dict(self._settings)

    def report(self, **status) -> None:
        self._send(STATUS_MESSAGE, json.dumps(status).encode())

    def send_preview(self, jpeg: bytes) -> None:
        self._send(JPEG_MESSAGE, jpeg)

    def _send(self, kind: bytes, payload: bytes) -> None:
        with self._out_lock:
            self._out.write(kind + len(payload).to_bytes(4, "big") + payload)
            self._out.flush()

    def _read_settings(self) -> None:
        for line in sys.stdin:
            try:
                changes = json.loads(line)
            except ValueError:
                continue
            with self._settings_lock:
                self._settings.update(changes)
        self.closed.set()


class CameraReader:
    """Reads the camera as MJPEG on its own thread and keeps the newest frame."""

    def __init__(self, device: str, on_failure):
        cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, FRAME_SIZE[0])
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, FRAME_SIZE[1])
        cap.set(cv2.CAP_PROP_FPS, FPS)
        ok, frame = cap.read() if cap.isOpened() else (False, None)
        if not ok:
            cap.release()
            raise EngineError("Couldn't read the camera. It may be in use by another app.")
        self.height, self.width = frame.shape[:2]
        self.failed = False
        self._cap = cap
        self._on_failure = on_failure
        self._frame, self._frame_id = frame, 1
        self._ready = threading.Condition()
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._read_frames, daemon=True)
        self._thread.start()

    def next_frame(self, last_id: int, timeout: float = 1.0) -> tuple:
        """Return (frame, id) once there is a frame newer than `last_id`, or (None, last_id) after `timeout`."""
        with self._ready:
            self._ready.wait_for(lambda: self._frame_id != last_id or self._stopping.is_set(), timeout)
            if self._frame_id == last_id:
                return None, last_id
            return self._frame, self._frame_id

    def close(self) -> None:
        self._stopping.set()
        self._thread.join(timeout=2)
        self._cap.release()

    def _read_frames(self) -> None:
        while not self._stopping.is_set():
            ok, frame = self._cap.read()
            if not ok:
                self.failed = True
                self._stopping.set()
                self._on_failure()
            with self._ready:
                if ok:
                    self._frame, self._frame_id = frame, self._frame_id + 1
                self._ready.notify()


class VirtualCamera:
    """A v4l2loopback device: what's written here, video apps see as a camera."""

    def __init__(self, device: str, width: int, height: int):
        # struct v4l2_format: the buffer type, then a struct v4l2_pix_format at offset 8.
        fmt = bytearray(208)
        struct.pack_into("<I4x12I", fmt, 0, V4L2_BUF_TYPE_VIDEO_OUTPUT, width, height, V4L2_PIX_FMT_YUYV,
                         V4L2_FIELD_NONE, width * 2, width * height * 2, V4L2_COLORSPACE_SRGB, 0, 0, 0, 0, 0)
        try:
            self._fd = os.open(device, os.O_RDWR)
            fcntl.ioctl(self._fd, VIDIOC_S_FMT, fmt)
        except OSError as e:
            raise EngineError(f"Couldn't use the virtual camera {device}: {e.strerror}.") from None

    def write(self, frame: np.ndarray) -> None:
        os.write(self._fd, cv2.cvtColor(frame, cv2.COLOR_BGR2YUV_YUY2).tobytes())

    def close(self) -> None:
        os.close(self._fd)


class PersonMatte:
    """Finds the person in each frame with RobustVideoMatting.

    RVM is recurrent: it carries state from one frame to the next, which keeps the edges steady.
    That state starts over when the model changes and after the effect has been off.
    """

    def __init__(self):
        if hasattr(ort, "preload_dlls"):
            try:
                ort.preload_dlls()  # CUDA and cuDNN from the runtime's nvidia-* wheels.
            except Exception:  # noqa: BLE001 - the CPU still works without them.
                pass
        self._gpu = "CUDAExecutionProvider" in ort.get_available_providers()
        self._sessions = {}  # model file -> InferenceSession
        self._session = None
        self._ratio = None
        self._states = None
        self.quality = None
        self.label = None  # The model's name, for the status.
        self.device = None  # "GPU" or "CPU", for the status.

    def load(self, quality: str) -> None:
        filename, ratio, label = QUALITIES[quality]
        if filename not in self._sessions:
            path = find_model(filename)
            if path is None:
                raise RuntimeError(f"{filename} is missing or doesn't match its checksum")
            options = ort.SessionOptions()
            options.log_severity_level = 3
            providers = [("CUDAExecutionProvider", {"cudnn_conv_algo_search": "HEURISTIC"})] if self._gpu else []
            self._sessions[filename] = ort.InferenceSession(path, options, providers=providers + ["CPUExecutionProvider"])
        self._session = self._sessions[filename]
        self._ratio = np.array([ratio], np.float32)
        self.quality, self.label = quality, label
        self.device = "GPU" if self._session.get_providers()[0] == "CUDAExecutionProvider" else "CPU"
        self.reset()

    def reset(self) -> None:
        self._states = None

    def infer(self, frame: np.ndarray) -> np.ndarray:
        """The person's alpha matte for a BGR frame: float32, 1 where the person is, 0 elsewhere."""
        if self._states is None:
            self._states = [np.zeros((1, 1, 1, 1), np.float32)] * 4
        src = cv2.dnn.blobFromImage(frame, 1 / 255.0, swapRB=True)
        pha, *self._states = self._session.run(["pha", "r1o", "r2o", "r3o", "r4o"], {
            "src": src, "r1i": self._states[0], "r2i": self._states[1], "r3i": self._states[2],
            "r4i": self._states[3], "downsample_ratio": self._ratio})
        return pha[0, 0]


def soften_edges(alpha: np.ndarray) -> np.ndarray:
    """Widen the matte by a pixel and feather it, so the person's outline blends in."""
    return cv2.GaussianBlur(cv2.dilate(alpha, _EDGE_KERNEL), (5, 5), 0)


class Backgrounds:
    """Makes the background that goes behind the person, for each effect."""

    def __init__(self, width: int, height: int):
        self.width, self.height = width, height
        self._picture_path = self._picture = None
        self._color = self._solid = None

    def make(self, settings: dict, frame: np.ndarray, alpha: np.ndarray) -> np.ndarray:
        if settings["mode"] == "blur":
            return self.blurred(frame, alpha, settings["blur"], settings["dim"])
        if settings["mode"] == "replace":
            return self.picture(settings["image"])
        return self.solid(settings["color"])

    def blurred(self, frame: np.ndarray, alpha: np.ndarray, strength: float, dim: float) -> np.ndarray:
        """The frame blurred and dimmed, at a quarter of the resolution.

        Only background pixels go into the blur (a normalized convolution), so the person doesn't
        smear into a halo around themselves. Where the person covers almost everything around a
        pixel, a plain blur fills in.
        """
        size = (self.width // 4, self.height // 4)
        small = cv2.resize(frame, size, interpolation=cv2.INTER_AREA).astype(np.float32)
        weight = 1.0 - cv2.resize(alpha, size, interpolation=cv2.INTER_AREA)
        weight *= weight
        sigma = 1.5 + 12.0 * strength
        weighted = cv2.GaussianBlur(small * weight[..., None], (0, 0), sigma)
        coverage = cv2.GaussianBlur(weight, (0, 0), sigma)[..., None]
        plain = cv2.GaussianBlur(small, (0, 0), sigma)
        mix = np.minimum(coverage * 8.0, 1.0)
        background = (weighted / np.maximum(coverage, 1e-4) * mix + plain * (1.0 - mix)) * (1.0 - dim)
        return cv2.resize(background.clip(0, 255).astype(np.uint8), (self.width, self.height),
                          interpolation=cv2.INTER_LINEAR)

    def picture(self, path: str) -> np.ndarray:
        """The image at `path`, scaled and center-cropped to fill the frame. Cached per path."""
        if path != self._picture_path or self._picture is None:
            image = cv2.imread(path, cv2.IMREAD_COLOR) if path else None
            if image is None:
                # A soft dark gradient until an image is chosen, or if it can't be read.
                ramp = np.linspace(80, 30, self.height, dtype=np.float32)[:, None, None]
                image = np.broadcast_to(ramp, (self.height, self.width, 3)).astype(np.uint8)
            else:
                scale = max(self.width / image.shape[1], self.height / image.shape[0])
                size = (int(np.ceil(image.shape[1] * scale)), int(np.ceil(image.shape[0] * scale)))
                image = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
                y, x = (image.shape[0] - self.height) // 2, (image.shape[1] - self.width) // 2
                image = np.ascontiguousarray(image[y:y + self.height, x:x + self.width])
            self._picture_path, self._picture = path, image
        return self._picture

    def solid(self, color: str) -> np.ndarray:
        """A frame of one color, given as "#rrggbb". Cached per color."""
        if color != self._color:
            r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
            self._color, self._solid = color, np.full((self.height, self.width, 3), (b, g, r), np.uint8)
        return self._solid


class PreviewEncoder:
    """Encodes the newest output frame as JPEG on its own thread and sends it to the panel."""

    def __init__(self, link: PanelLink):
        self._link = link
        self._frame = None
        self._ready = threading.Condition()
        self._stopping = threading.Event()
        threading.Thread(target=self._encode_frames, daemon=True).start()

    def offer(self, frame: np.ndarray) -> None:
        """Hand over the latest frame; an older one that hasn't been encoded yet is skipped."""
        with self._ready:
            self._frame = frame
            self._ready.notify()

    def close(self) -> None:
        self._stopping.set()
        with self._ready:
            self._ready.notify()

    def _encode_frames(self) -> None:
        while not self._stopping.is_set():
            with self._ready:
                self._ready.wait_for(lambda: self._frame is not None or self._stopping.is_set(), timeout=1)
                frame, self._frame = self._frame, None
            if frame is not None:
                ok, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
                if ok:
                    self._link.send_preview(jpeg.tobytes())


def main() -> int:
    """Run until the panel closes stdin. Returns the process exit code."""
    link = PanelLink()
    settings = link.settings()
    camera = None
    try:
        camera = CameraReader(settings["device"], on_failure=lambda: link.report(
            state="error", error="The camera stopped sending video."))
        vcam = VirtualCamera(settings["vcam"], camera.width, camera.height)
    except EngineError as e:
        if camera is not None:
            camera.close()
        link.report(state="error", error=str(e))
        return 1

    matte = PersonMatte()
    backgrounds = Backgrounds(camera.width, camera.height)
    previews = PreviewEncoder(link)
    frame_id = 0
    frames, inference_time, window_start = 0, 0.0, time.monotonic()
    try:
        while not link.closed.is_set() and not camera.failed:
            frame, frame_id = camera.next_frame(frame_id)
            if frame is None:
                continue
            settings = link.settings()

            if settings["mode"] == "off":
                matte.reset()
                output = frame
            else:
                if settings["quality"] != matte.quality:
                    matte.load(settings["quality"])
                started = time.perf_counter()
                alpha = matte.infer(frame)
                inference_time += time.perf_counter() - started
                alpha = soften_edges(alpha)
                background = backgrounds.make(settings, frame, alpha)
                output = cv2.blendLinear(frame, background, alpha, 1.0 - alpha)

            vcam.write(output)
            if settings.get("preview"):
                previews.offer(output)

            frames += 1
            now = time.monotonic()
            if now - window_start >= STATUS_INTERVAL:
                status = {"state": "running", "fps": round(frames / (now - window_start), 1),
                          "mode": settings["mode"]}
                if settings["mode"] != "off":
                    status.update(ms=round(inference_time / frames * 1000, 1), model=matte.label,
                                  device=matte.device)
                link.report(**status)
                frames, inference_time, window_start = 0, 0.0, now
    except BrokenPipeError:
        return 0  # The panel went away.
    except Exception as e:  # noqa: BLE001 - show any failure in the panel.
        link.report(state="error", error=f"The background engine failed: {e}")
        return 1
    finally:
        previews.close()
        camera.close()
        vcam.close()
    return 1 if camera.failed else 0


if __name__ == "__main__":
    sys.exit(main())
