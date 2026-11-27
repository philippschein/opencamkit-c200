# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Philipp Schein
"""Camera controls, read and set through anker-powerconf-c200-linux-tools.

The CLI does the device work: UVC extension-unit queries for the vendor controls (field of
view, HDR, mirror, anti-flicker) and V4L2 ioctls for the standard ones. This module runs it,
parses what it prints, and adds each control's range from `v4l2-ctl -L`.
"""

import os
import re
import shutil
import subprocess
import threading

TOOL_NAME = "anker-powerconf-c200-linux-tools"
TOOL_TIMEOUT = 5  # seconds per CLI call

# The vendor extension-unit controls the CLI offers. v4l2-ctl can't see them, so their kinds are fixed here.
VENDOR_KINDS = {
    "fov": "fov",
    "hdr": "bool",
    "horizontal_flip": "bool",
    "vertical_screen": "bool",
    "anti_flicker": "u8",
}

# The ranges a C200 (291a:3369) reports, used when v4l2-ctl isn't installed.
FALLBACK_RANGES = {
    "brightness": {"type": "int", "min": 0, "max": 100, "step": 1, "default": 50},
    "contrast": {"type": "int", "min": 0, "max": 100, "step": 1, "default": 50},
    "saturation": {"type": "int", "min": 0, "max": 100, "step": 1, "default": 50},
    "hue": {"type": "int", "min": 0, "max": 3, "step": 1, "default": 1},
    "white_balance_automatic": {"type": "bool", "default": 1},
    "gamma": {"type": "int", "min": 0, "max": 800, "step": 1, "default": 400},
    "power_line_frequency": {"type": "menu", "min": 0, "max": 2, "default": 0,
                             "menu": {0: "Disabled", 1: "50 Hz", 2: "60 Hz"}},
    "white_balance_temperature": {"type": "int", "min": 2300, "max": 6500, "step": 1, "default": 4500},
    "sharpness": {"type": "int", "min": 0, "max": 100, "step": 1, "default": 50},
    "auto_exposure": {"type": "menu", "min": 0, "max": 3, "default": 0, "menu": {1: "Manual Mode"}},
    "exposure_time_absolute": {"type": "int", "min": 1, "max": 1000, "step": 1, "default": 156},
    "pan_absolute": {"type": "int", "min": -36000, "max": 36000, "step": 3600, "default": 0},
    "tilt_absolute": {"type": "int", "min": -36000, "max": 36000, "step": 3600, "default": 0},
    "focus_absolute": {"type": "int", "min": 300, "max": 650, "step": 1, "default": 300},
    "focus_automatic_continuous": {"type": "bool", "default": 1},
    "zoom_absolute": {"type": "int", "min": 100, "max": 400, "step": 1, "default": 100},
}

# `v4l2-ctl -L` prints one line per control and one line per menu item, for example:
#     brightness 0x00980900 (int)    : min=0 max=100 step=1 default=50 value=50
#     power_line_frequency 0x00980918 (menu)   : min=0 max=2 default=0 value=1 (50 Hz)
#             1: 50 Hz
_CONTROL_LINE = re.compile(r"^\s*(\w+)\s+0x[0-9a-f]+\s+\((\w+)\)\s*:\s*(.*)$")
_MENU_ITEM_LINE = re.compile(r"^\s+(-?\d+):\s*(.+)$")


class ToolError(Exception):
    """The CLI is missing, failed or timed out. The message is meant for the user."""


def find_tool(path: str | None = None) -> str:
    """Return the CLI to use: `path` if given, else the one on PATH, else ~/.local/bin's."""
    tool = path or shutil.which(TOOL_NAME) or os.path.expanduser(f"~/.local/bin/{TOOL_NAME}")
    if not (os.path.isfile(tool) and os.access(tool, os.X_OK)):
        raise ToolError(f"Can't find {TOOL_NAME}. Install it, or pass --tool PATH.")
    return tool


def parse_v4l2_ctl(text: str) -> dict:
    """Parse `v4l2-ctl -L` into {name: {type, min, max, step, default, inactive, menu}}."""
    ranges = {}
    current = None
    for line in text.splitlines():
        match = _CONTROL_LINE.match(line)
        if match:
            name, v4l2_type, rest = match.groups()
            info = {"type": v4l2_type if v4l2_type in ("bool", "menu") else "int"}
            for key in ("min", "max", "step", "default"):
                found = re.search(rf"\b{key}=(-?\d+)", rest)
                if found:
                    info[key] = int(found.group(1))
            flags = re.search(r"flags=(.*)$", rest)
            info["inactive"] = bool(flags and "inactive" in flags.group(1))
            if v4l2_type == "menu":
                info["menu"] = {}
            ranges[name] = info
            current = info
            continue
        match = _MENU_ITEM_LINE.match(line)
        if match and current is not None and "menu" in current:
            current["menu"][int(match.group(1))] = match.group(2).strip()
    return ranges


def parse_value(kind: str, text: str) -> bool | int:
    """Turn a value the CLI printed ("on", "95 (wide)", "-3600") into a bool or an int."""
    if kind == "bool":
        if text not in ("on", "off"):
            raise ValueError(f"unexpected output {text!r}")
        return text == "on"
    match = re.match(r"-?\d+", text)
    if not match:
        raise ValueError(f"unexpected output {text!r}")
    return int(match.group())


class Camera:
    """One camera's controls. CLI calls are serialized: one process at a time."""

    def __init__(self, tool: str, device: str):
        self.tool = tool
        self.device = device
        self._lock = threading.Lock()
        self.controls = self._list_controls()  # name -> description, in the CLI's order
        self.ranges = self._read_ranges()

    def state(self) -> dict:
        """Every control's value, range and availability, as the page shows them."""
        self.ranges = self._read_ranges()  # "inactive" changes when automatic modes are switched
        controls = [self._describe(name, description) for name, description in self.controls.items()]
        return {"device": self.device, "controls": controls}

    def set(self, name: str, value: bool | int) -> bool | int:
        """Set a control and return the value the camera reports back."""
        if name not in self.controls:
            raise ValueError(f"unknown control {name!r}")
        kind = self._kind(name)
        if kind == "bool":
            if not isinstance(value, bool):
                raise ValueError("expected true or false")
            arg = "on" if value else "off"
        else:
            if isinstance(value, bool) or not isinstance(value, int) or not -2**31 <= value < 2**31:
                raise ValueError("expected an integer")
            arg = str(value)
        printed = self._run("set", name, arg)  # The CLI reads the value back after setting it.
        return parse_value(kind, printed.splitlines()[-1] if printed else "")

    def _describe(self, name: str, description: str) -> dict:
        info = self.ranges.get(name, {})
        kind = self._kind(name)
        control = {"name": name, "description": description, "kind": kind,
                   "inactive": info.get("inactive", False)}
        for key in ("min", "max", "step", "default"):
            if key in info:
                control[key] = info[key]
        if "menu" in info:
            control["menu"] = sorted(info["menu"].items())
        try:
            control["value"] = parse_value(kind, self._run("get", name))
            control["ok"] = True
        except (ToolError, ValueError) as e:
            control["ok"] = False  # The page hides controls this camera doesn't answer.
            control["error"] = str(e)
        return control

    def _kind(self, name: str) -> str:
        return VENDOR_KINDS.get(name) or self.ranges.get(name, {}).get("type", "int")

    def _run(self, *args: str) -> str:
        try:
            with self._lock:
                proc = subprocess.run([self.tool, "--device", self.device, *args],
                                      capture_output=True, text=True, timeout=TOOL_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise ToolError(f"{args[0]} timed out") from None
        if proc.returncode != 0:
            raise ToolError((proc.stderr or proc.stdout).strip() or f"exit status {proc.returncode}")
        return proc.stdout.strip()

    def _list_controls(self) -> dict:
        controls = {}
        for line in self._run("list-controls").splitlines():
            parts = line.split(None, 1)
            if parts:
                controls[parts[0]] = parts[1] if len(parts) > 1 else ""
        return controls

    def _read_ranges(self) -> dict:
        ranges = dict(FALLBACK_RANGES)
        v4l2_ctl = shutil.which("v4l2-ctl")
        if v4l2_ctl:
            try:
                proc = subprocess.run([v4l2_ctl, "-d", self.device, "-L"],
                                      capture_output=True, text=True, timeout=TOOL_TIMEOUT)
                if proc.returncode == 0:
                    ranges.update(parse_v4l2_ctl(proc.stdout))
            except subprocess.TimeoutExpired:
                pass
        return ranges
