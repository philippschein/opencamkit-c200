#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Philipp Schein
"""Read-only probe of a UVC camera's extension units (vendor controls) on Linux.

It finds the extension units in the camera's USB descriptors, then asks the uvcvideo driver
about every control they advertise, using only these three read requests:

    GET_INFO  what the control supports (GET, SET, ...)
    GET_LEN   the control's payload length in bytes
    GET_CUR   the control's current value

It never sends SET_CUR or any other request that changes the camera; query() refuses anything
else. Output goes to stdout, starting with the date, kernel, distribution and USB device.

    python3 tools/xu_probe.py [--device /dev/video0] [--try-length N]

--try-length N additionally sends each control one GET_CUR with an N-byte buffer, to show how
the driver treats a buffer size that doesn't match GET_LEN.
"""

import argparse
import ctypes
import datetime
import errno
import fcntl
import os
import platform
import sys

UVCIOC_CTRL_QUERY = 0xC0107521  # _IOWR('u', 0x21, struct uvc_xu_control_query), linux/uvcvideo.h

# The only requests this probe sends; all three are reads in the UVC class specification. SET_CUR (0x01) is never used.
GET_CUR = 0x81
GET_LEN = 0x85
GET_INFO = 0x86
READ_REQUESTS = {GET_CUR, GET_LEN, GET_INFO}

# The capability bits GET_INFO returns, lowest bit first.
INFO_BITS = ["GET", "SET", "disabled by automatic mode", "autoupdate", "asynchronous", "disabled by commit state"]

USB_INTERFACE = 0x04
CS_INTERFACE = 0x24
VC_EXTENSION_UNIT = 0x06
VIDEO_CLASS, VIDEO_CONTROL_SUBCLASS = 0x0E, 0x01


class XuQuery(ctypes.Structure):
    """struct uvc_xu_control_query from linux/uvcvideo.h."""
    _fields_ = [("unit", ctypes.c_uint8), ("selector", ctypes.c_uint8), ("query", ctypes.c_uint8),
                ("size", ctypes.c_uint16), ("data", ctypes.POINTER(ctypes.c_uint8))]


def query(fd: int, unit: int, selector: int, request: int, size: int) -> bytes:
    """Send one read request to an extension-unit control; raises OSError if the driver refuses."""
    if request not in READ_REQUESTS:
        raise ValueError("this probe only sends GET_INFO, GET_LEN and GET_CUR")
    buffer = (ctypes.c_uint8 * size)()
    fcntl.ioctl(fd, UVCIOC_CTRL_QUERY, XuQuery(unit, selector, request, size, buffer))
    return bytes(buffer)


def usb_device_dir(video_device: str) -> str:
    """The sysfs folder of the USB device behind a /dev/videoN node."""
    name = os.path.basename(os.path.realpath(video_device))
    interface = os.path.realpath(f"/sys/class/video4linux/{name}/device")
    device = os.path.dirname(interface)
    if not os.path.isfile(os.path.join(device, "descriptors")):
        sys.exit(f"xu_probe: {video_device} doesn't look like a USB camera")
    return device


def extension_units(descriptors: bytes) -> list[dict]:
    """Parse the extension-unit descriptors of the VideoControl interface."""
    units = []
    in_video_control = False
    i = 0
    while i + 2 <= len(descriptors):
        length, kind = descriptors[i], descriptors[i + 1]
        if length < 2:
            break
        d = descriptors[i:i + length]
        if kind == USB_INTERFACE:
            in_video_control = length >= 7 and d[5] == VIDEO_CLASS and d[6] == VIDEO_CONTROL_SUBCLASS
        elif kind == CS_INTERFACE and in_video_control and length >= 24 and d[2] == VC_EXTENSION_UNIT:
            pins = d[21]
            control_size = d[22 + pins]
            bitmap = d[23 + pins:23 + pins + control_size]
            units.append({
                "unit": d[3],
                "guid": d[4:20],
                "num_controls": d[20],
                "sources": list(d[22:22 + pins]),
                "bitmap": bitmap,
                # Bit n of bmControls set means control selector n + 1 exists.
                "selectors": [byte * 8 + bit + 1 for byte, bits in enumerate(bitmap) for bit in range(8) if bits >> bit & 1],
            })
        i += length
    return units


def guid_string(raw: bytes) -> str:
    """The GUID as lsusb, Windows and cameractrls write it: the first three fields are little-endian."""
    h = (raw[3::-1] + raw[5:3:-1] + raw[7:5:-1] + raw[8:]).hex()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


def info_text(info: int) -> str:
    flags = [name for bit, name in enumerate(INFO_BITS) if info >> bit & 1]
    return f"0x{info:02x} ({', '.join(flags) or 'nothing'})"


def hex_rows(data: bytes, indent: str) -> str:
    return "\n".join(indent + data[i:i + 16].hex(" ") for i in range(0, len(data), 16))


def read_sysfs(device_dir: str, name: str) -> str:
    try:
        with open(os.path.join(device_dir, name)) as f:
            return f.read().strip()
    except OSError:
        return "?"


def os_release_name() -> str:
    try:
        with open("/etc/os-release") as f:
            fields = dict(line.rstrip("\n").split("=", 1) for line in f if "=" in line)
        return fields.get("PRETTY_NAME", "?").strip('"')
    except OSError:
        return "?"


def error_name(e: OSError) -> str:
    return errno.errorcode.get(e.errno, str(e.errno))


def probe_control(fd: int, unit: int, selector: int, try_length: int | None) -> None:
    print(f"\n  selector 0x{selector:02x}")
    try:
        info = query(fd, unit, selector, GET_INFO, 1)[0]
    except OSError as e:
        # uvcvideo answers ENOENT when it can't set the control up, e.g. because the camera
        # doesn't answer the driver's own GET_INFO/GET_LEN for it.
        print(f"    GET_INFO  failed: {error_name(e)}")
        return
    print(f"    GET_INFO  {info_text(info)}")
    try:
        length = int.from_bytes(query(fd, unit, selector, GET_LEN, 2), "little")
    except OSError as e:
        print(f"    GET_LEN   failed: {error_name(e)}")
        return
    print(f"    GET_LEN   {length}")
    try:
        value = query(fd, unit, selector, GET_CUR, length)
        print(f"    GET_CUR   {length} bytes:\n{hex_rows(value, ' ' * 14)}")
    except OSError as e:
        print(f"    GET_CUR   failed: {error_name(e)}")
    if try_length is not None and try_length != length:
        try:
            query(fd, unit, selector, GET_CUR, try_length)
            print(f"    GET_CUR with a {try_length}-byte buffer: accepted")
        except OSError as e:
            print(f"    GET_CUR with a {try_length}-byte buffer: {error_name(e)}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only probe of a UVC camera's extension units.")
    parser.add_argument("--device", default="/dev/video0", help="video device node (default: %(default)s)")
    parser.add_argument("--try-length", type=int, metavar="N",
                        help="also send each control a GET_CUR with an N-byte buffer")
    args = parser.parse_args()

    device_dir = usb_device_dir(args.device)
    with open(os.path.join(device_dir, "descriptors"), "rb") as f:
        units = extension_units(f.read())
    bcd = read_sysfs(device_dir, "bcdDevice")

    print("# xu_probe.py: read-only UVC extension-unit probe (GET_INFO, GET_LEN, GET_CUR only)")
    print(f"date:     {datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    print(f"kernel:   {platform.system()} {platform.release()}")
    print(f"distro:   {os_release_name()}")
    print(f"command:  xu_probe.py {' '.join(sys.argv[1:])}".rstrip())
    print(f"device:   {args.device}")
    print(f"usb:      {read_sysfs(device_dir, 'idVendor')}:{read_sysfs(device_dir, 'idProduct')}, "
          f"firmware (bcdDevice) {bcd[:2].lstrip('0') or '0'}.{bcd[2:]}, "
          f"\"{read_sysfs(device_dir, 'manufacturer')}\" / \"{read_sysfs(device_dir, 'product')}\"")
    if not units:
        print("\nNo extension units found.")
        return 1

    fd = os.open(args.device, os.O_RDWR)
    try:
        for unit in units:
            print(f"\nextension unit {unit['unit']}")
            print(f"  guid:      {guid_string(unit['guid'])}")
            print(f"  raw guid:  {unit['guid'].hex(' ')}")
            print(f"  sources:   {', '.join(map(str, unit['sources']))}")
            print(f"  controls:  bNumControls {unit['num_controls']}, bmControls {unit['bitmap'].hex(' ')}"
                  f" -> selectors {' '.join(f'0x{s:02x}' for s in unit['selectors'])}")
            for selector in unit["selectors"]:
                probe_control(fd, unit["unit"], selector, args.try_length)
    finally:
        os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
