# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Philipp Schein
"""Tests for reading the CLI's and v4l2-ctl's output (c200ui/camera.py). No camera needed."""

import os
import stat
import tempfile
import textwrap
import unittest

from c200ui.camera import Camera, parse_v4l2_ctl, parse_value


class ParseValueTest(unittest.TestCase):
    """What `anker-powerconf-c200-linux-tools get` prints, turned into values."""

    def test_field_of_view_with_label(self):
        self.assertEqual(parse_value("fov", "95 (wide)"), 95)
        self.assertEqual(parse_value("fov", "65 (narrow)"), 65)

    def test_field_of_view_without_label(self):
        self.assertEqual(parse_value("fov", "70"), 70)  # values other than the presets have no label

    def test_switches(self):
        self.assertIs(parse_value("bool", "on"), True)
        self.assertIs(parse_value("bool", "off"), False)

    def test_negative_number(self):
        self.assertEqual(parse_value("int", "-3600"), -3600)  # pan and tilt go below zero

    def test_menu_and_byte_values(self):
        self.assertEqual(parse_value("menu", "1"), 1)
        self.assertEqual(parse_value("u8", "0"), 0)

    def test_unexpected_output_is_rejected(self):
        for kind, text in (("bool", "yes"), ("bool", "1"), ("int", ""), ("int", "wide"), ("fov", "(wide)")):
            with self.subTest(kind=kind, text=text), self.assertRaises(ValueError):
                parse_value(kind, text)


# Lines as `v4l2-ctl -d /dev/video0 -L` printed them for a C200.
V4L2_CTL_OUTPUT = textwrap.dedent("""\
    User Controls

                         brightness 0x00980900 (int)    : min=0 max=100 step=1 default=50 value=50 flags=0x00001000
            white_balance_automatic 0x0098090c (bool)   : default=1 value=1
               power_line_frequency 0x00980918 (menu)   : min=0 max=2 default=0 value=1 (50 Hz)
    \t\t\t\t0: Disabled
    \t\t\t\t1: 50 Hz
    \t\t\t\t2: 60 Hz
          white_balance_temperature 0x0098091a (int)    : min=2300 max=6500 step=1 default=4500 value=168 flags=inactive, 0x00001000

    Camera Controls

                      auto_exposure 0x009a0901 (menu)   : min=0 max=3 default=0 value=0
    \t\t\t\t1: Manual Mode
                       pan_absolute 0x009a0908 (int)    : min=-36000 max=36000 step=3600 default=0 value=0 flags=0x00001000
    """)


class ParseV4l2CtlTest(unittest.TestCase):
    def setUp(self):
        self.ranges = parse_v4l2_ctl(V4L2_CTL_OUTPUT)

    def test_finds_every_control_and_skips_headings(self):
        self.assertEqual(set(self.ranges), {"brightness", "white_balance_automatic", "power_line_frequency",
                                            "white_balance_temperature", "auto_exposure", "pan_absolute"})

    def test_integer_range(self):
        self.assertEqual(self.ranges["brightness"],
                         {"type": "int", "min": 0, "max": 100, "step": 1, "default": 50, "inactive": False})
        self.assertEqual(self.ranges["pan_absolute"]["min"], -36000)

    def test_inactive_flag(self):
        self.assertTrue(self.ranges["white_balance_temperature"]["inactive"])

    def test_bool(self):
        self.assertEqual(self.ranges["white_balance_automatic"], {"type": "bool", "default": 1, "inactive": False})

    def test_menu_items(self):
        self.assertEqual(self.ranges["power_line_frequency"]["menu"], {0: "Disabled", 1: "50 Hz", 2: "60 Hz"})
        self.assertEqual(self.ranges["auto_exposure"]["menu"], {1: "Manual Mode"})  # the C200 lists only Manual


# A stand-in for anker-powerconf-c200-linux-tools that answers like the real one.
FAKE_CLI = textwrap.dedent("""\
    #!/bin/sh
    shift 2  # --device DEVICE
    case "$1" in
      list-controls)
        printf 'fov                          Vendor FOV preset/value\\n'
        printf 'hdr                          Vendor HDR toggle\\n'
        printf 'pan_absolute                 Standard UVC pan\\n'
        printf 'vertical_screen              Vendor vertical screen mode\\n' ;;
      get)
        case "$2" in
          fov) echo "95 (wide)" ;;
          hdr) echo on ;;
          pan_absolute) echo -3600 ;;
          *) echo "failed to read $2 from /dev/video0: No such file or directory" >&2; exit 1 ;;
        esac ;;
      set)
        case "$2" in
          fov) echo "78 (medium)" ;;  # the CLI prints the value it reads back after setting
          *) echo "$3" ;;
        esac ;;
    esac
    """)


class CameraWithFakeCliTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        tool = os.path.join(folder.name, "anker-powerconf-c200-linux-tools")
        with open(tool, "w") as f:
            f.write(FAKE_CLI)
        os.chmod(tool, stat.S_IRWXU)
        # /dev/null is no camera, so v4l2-ctl (if installed) fails and the built-in C200 ranges are used.
        self.camera = Camera(tool, "/dev/null")

    def test_lists_controls_in_the_cli_order(self):
        self.assertEqual(list(self.camera.controls), ["fov", "hdr", "pan_absolute", "vertical_screen"])
        self.assertEqual(self.camera.controls["hdr"], "Vendor HDR toggle")

    def test_state_reads_values(self):
        controls = {c["name"]: c for c in self.camera.state()["controls"]}
        self.assertEqual(controls["fov"]["value"], 95)
        self.assertIs(controls["hdr"]["value"], True)
        self.assertEqual(controls["pan_absolute"]["value"], -3600)
        self.assertEqual(controls["pan_absolute"]["step"], 3600)

    def test_state_marks_controls_the_camera_doesnt_answer(self):
        controls = {c["name"]: c for c in self.camera.state()["controls"]}
        self.assertFalse(controls["vertical_screen"]["ok"])
        self.assertIn("No such file or directory", controls["vertical_screen"]["error"])

    def test_set_returns_the_value_read_back(self):
        self.assertEqual(self.camera.set("fov", 78), 78)
        self.assertIs(self.camera.set("hdr", False), False)

    def test_set_rejects_wrong_types_before_running_the_cli(self):
        for name, value in (("hdr", 1), ("pan_absolute", True), ("pan_absolute", "50"), ("nope", 1)):
            with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                self.camera.set(name, value)


if __name__ == "__main__":
    unittest.main()
