# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Philipp Schein
"""The live preview: the camera's own MJPEG stream, piped out of gst-launch-1.0.

While background effects run, the engine has the camera to itself, and the server shows the
engine's output instead (see BackgroundEffects.preview_frames).
"""

import select
import shutil
import subprocess
import tempfile
import threading

CAPS = "image/jpeg,width=1280,height=720"
BOUNDARY = "c200frame"  # The multipart boundary of every preview stream.
CHUNK_SIZE = 65536
FIRST_FRAME_TIMEOUT = 8  # seconds


class PreviewError(Exception):
    """The preview didn't start. The message says why, for the page to show."""


class CameraPreview:
    """Runs at most one gst-launch-1.0 process that streams the camera as multipart MJPEG."""

    def __init__(self, device: str):
        self.device = device
        self.error = ""  # Why the last preview didn't start; the page asks for it.
        self._procs = set()
        self._lock = threading.Lock()

    def start(self) -> subprocess.Popen:
        """Start streaming, replacing any preview that is already running."""
        gst = shutil.which("gst-launch-1.0")
        if not gst:
            raise PreviewError("The live preview needs gst-launch-1.0 (package gstreamer1.0-tools).")
        with self._lock:
            self.stop_all()
            errors = tempfile.TemporaryFile()  # A file, so a chatty stderr can never block gst.
            proc = subprocess.Popen(
                [gst, "-q", "v4l2src", f"device={self.device}", "!", CAPS, "!",
                 "multipartmux", f"boundary={BOUNDARY}", "!", "fdsink", "fd=1"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors)
            proc.errors = errors
            self._procs.add(proc)
        return proc

    def first_chunk(self, proc: subprocess.Popen) -> bytes:
        """Wait for the stream's first bytes. Raise PreviewError with the reason if none come."""
        ready, _, _ = select.select([proc.stdout], [], [], FIRST_FRAME_TIMEOUT)
        chunk = proc.stdout.read1(CHUNK_SIZE) if ready else b""
        if not chunk:
            self.error = self._failure_reason(proc) if ready else "The camera didn't send any video."
            raise PreviewError(self.error)
        self.error = ""
        return chunk

    def close(self, proc: subprocess.Popen) -> None:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        proc.stdout.close()
        proc.errors.close()
        self._procs.discard(proc)

    def stop_all(self) -> None:
        """End every preview, freeing the camera."""
        for proc in list(self._procs):
            self.close(proc)

    @staticmethod
    def _failure_reason(proc: subprocess.Popen) -> str:
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        proc.errors.seek(0)
        text = proc.errors.read().decode(errors="replace")
        # gst-launch reports "ERROR: from element /GstPipeline:...: <message>".
        message = next((line.split(": ", 2)[-1] for line in text.splitlines() if line.startswith("ERROR:")),
                       text.strip().splitlines()[-1] if text.strip() else "The preview stopped.")
        if "busy" in message.lower():
            return "The camera is busy, probably in use by another app."
        return message
