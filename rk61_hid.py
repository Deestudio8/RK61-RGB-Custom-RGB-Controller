#!/usr/bin/env python3
"""
Royal Kludge RK61 (SinoWealth 258A:00E1) Cross-Platform USB HID RGB Controller
Implements the 65-byte 0x0A USB HID Feature Report protocol for:
  - Volatile RAM live RGB streaming (0x06 0x00) at ~13.5 FPS with zero flash wear
  - All 21 hardware RGB modes (Steady, Breathing, Neon Stream, Wave, Custom Per-Key, etc.)
  - Brightness (0..5), Animation Speed (1..5), Sleep Timer (1..5), Random Colors toggle
  - Per-Key 61-key ANSI RGB color map (exact bIndex mapping for 258A:00E1)
  - Linux hidraw + udev rule installer & Windows hidapi / native Win32 HID backend
"""

import os
import sys
import json
import time
import glob
import argparse
import subprocess
from typing import Any, Dict, List, Optional, Tuple

IS_WINDOWS = sys.platform.startswith("win")
IS_LINUX = sys.platform.startswith("linux")

if IS_LINUX:
    import fcntl
    # Linux ioctl HIDIOCSFEATURE(65): _IOC(_IOC_READ|_IOC_WRITE, 'H', 0x06, 65)
    HIDIOCSFEATURE_65 = (3 << 30) | (65 << 16) | (ord("H") << 8) | 0x06
else:
    fcntl = None  # type: ignore
    HIDIOCSFEATURE_65 = 0

BUFFER_SIZE = 65
CUSTOM_BUFFERS_COUNT = 7
REPORT_ID = 0x0A

# Supported SinoWealth / Royal Kludge VID & common RK61 PIDs (primary: 258A:00E1)
RK_VENDOR_ID = 0x258A
RK_VENDOR_HEX = "0000258A"

RK61_MODES: List[Tuple[int, str]] = [
    (17, "Steady (Static)"),
    (18, "Breathing"),
    (1, "Neon Stream"),
    (19, "Neon Cycle"),
    (4, "Sine Wave"),
    (2, "Ripples Shining"),
    (3, "Rotating Windmill"),
    (5, "Rainbow Roulette"),
    (6, "Stars Twinkle"),
    (7, "Layer Upon Layer"),
    (8, "Rich And Honored"),
    (9, "Marquee Effect"),
    (10, "Rotating Storm"),
    (11, "Serpentine Horse Race"),
    (12, "Retro Snake"),
    (13, "Diagonal Transformation"),
    (15, "Ambilight"),
    (16, "Streamer"),
    (20, "Shadow Disappear"),
    (21, "Flash Away"),
    (14, "Custom (Per-Key RGB)"),
]

# Exact 61-key ANSI layout & hardware bIndex for RK61RGB N (258A:00E1)
# Tuple: (label, bIndex, x1, y1, x2, y2)
RK61_KEYS: List[Tuple[str, int, int, int, int, int]] = [
    # Row 0 (Numbers)
    ("Esc", 1, 6, 7, 36, 40),
    ("1", 7, 54, 7, 84, 40),
    ("2", 13, 102, 7, 132, 40),
    ("3", 19, 149, 7, 179, 40),
    ("4", 25, 197, 7, 227, 40),
    ("5", 31, 244, 7, 274, 40),
    ("6", 37, 292, 7, 322, 40),
    ("7", 43, 340, 7, 370, 40),
    ("8", 49, 387, 8, 417, 41),
    ("9", 55, 434, 8, 464, 41),
    ("0", 61, 482, 8, 512, 41),
    ("-", 67, 530, 8, 560, 41),
    ("=", 73, 578, 8, 608, 41),
    ("Bksp", 79, 627, 9, 702, 42),
    # Row 1 (QWERTY)
    ("Tab", 2, 8, 55, 60, 88),
    ("Q", 8, 79, 56, 109, 89),
    ("W", 14, 125, 56, 155, 89),
    ("E", 20, 175, 56, 205, 89),
    ("R", 26, 221, 56, 251, 89),
    ("T", 32, 269, 56, 299, 89),
    ("Y", 38, 317, 56, 347, 89),
    ("U", 44, 364, 56, 394, 89),
    ("I", 50, 411, 56, 441, 89),
    ("O", 56, 459, 57, 489, 90),
    ("P", 62, 507, 57, 537, 90),
    ("[", 68, 554, 57, 584, 90),
    ("]", 74, 602, 57, 632, 90),
    ("\\", 80, 650, 57, 702, 90),
    # Row 2 (ASDF)
    ("Caps", 3, 9, 103, 73, 136),
    ("A", 9, 91, 103, 121, 136),
    ("S", 15, 138, 104, 168, 137),
    ("D", 21, 186, 104, 216, 137),
    ("F", 27, 234, 104, 264, 137),
    ("G", 33, 281, 104, 311, 137),
    ("H", 39, 329, 104, 359, 137),
    ("J", 45, 376, 104, 406, 137),
    ("K", 51, 423, 104, 453, 137),
    ("L", 57, 471, 104, 501, 137),
    (";", 63, 519, 104, 549, 137),
    ("'", 69, 566, 104, 596, 137),
    ("Enter", 81, 615, 104, 702, 137),
    # Row 3 (ZXCV)
    ("Shift", 4, 8, 151, 95, 184),
    ("Z", 16, 114, 151, 144, 184),
    ("X", 22, 162, 151, 192, 184),
    ("C", 28, 210, 151, 240, 184),
    ("V", 34, 258, 151, 288, 184),
    ("B", 40, 305, 151, 335, 184),
    ("N", 46, 352, 151, 382, 184),
    ("M", 52, 401, 152, 431, 185),
    (",", 58, 448, 152, 478, 185),
    (".", 64, 496, 152, 526, 185),
    ("/", 70, 544, 152, 574, 185),
    ("RShift", 82, 591, 152, 702, 185),
    # Row 4 (Bottom Mods & Spacebar)
    ("Ctrl", 5, 6, 198, 42, 231),
    ("Win", 11, 53, 198, 90, 231),
    ("Alt", 17, 101, 198, 138, 231),
    ("Space", 35, 150, 198, 456, 231),
    ("RAlt", 65, 467, 199, 505, 232),
    ("Menu", 71, 515, 199, 553, 232),
    ("RCtrl", 77, 563, 199, 601, 232),
    ("Fn", 83, 610, 199, 648, 232),
]


def parse_hex_color(hex_str: str) -> Tuple[int, int, int]:
    """Converts '#RRGGBB' to (r, g, b) integers clamped 0..255."""
    s = hex_str.strip().lstrip("#")
    if len(s) != 6:
        return (255, 0, 60)
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return (255, 0, 60)


def rgb_to_hex(rgb: Tuple[int, int, int]) -> str:
    return f"#{max(0, min(255, int(rgb[0]))):02X}{max(0, min(255, int(rgb[1]))):02X}{max(0, min(255, int(rgb[2]))):02X}"


# Balanced perceptual LED curve (gamma 1.45): keeps hues saturated while keeping mid/dark glow bright
_LED_GAMMA: Tuple[int, ...] = tuple(int(round(((i / 255.0) ** 1.45) * 255.0)) for i in range(256))


class _WinHidBackend:
    """Minimal Windows HID Feature Report wrapper supporting hidapi (`hid`) or native SetupAPI/hid.dll."""

    @staticmethod
    def _try_hidapi_module():
        try:
            import hid  # type: ignore
            return hid
        except Exception:
            return None

    @classmethod
    def enumerate_rk61(cls) -> Optional[Dict[str, Any]]:
        hid = cls._try_hidapi_module()
        if hid is not None and hasattr(hid, "enumerate"):
            try:
                candidates = [d for d in hid.enumerate(RK_VENDOR_ID, 0) if d.get("path")]
                # Prefer vendor-defined usage page (>= 0xFF00) or MI_01 interface which carries Report 0x0A
                def _score(d: Dict[str, Any]) -> Tuple[int, int]:
                    up = int(d.get("usage_page", 0) or 0)
                    iface = int(d.get("interface_number", -1) or -1)
                    raw_path = str(d.get("path", "")).lower()
                    return (
                        1 if up >= 0xFF00 else 0,
                        1 if (iface == 1 or "mi_01" in raw_path) else 0,
                    )

                candidates.sort(key=_score, reverse=True)
                for dev in candidates:
                    path = dev.get("path")
                    raw_path = path.decode("utf-8", "replace") if isinstance(path, bytes) else str(path)
                    pid = int(dev.get("product_id", 0x00E1) or 0x00E1)
                    name = str(dev.get("product_string") or "Royal Kludge RK61")
                    return {
                        "path": path,
                        "display_path": raw_path,
                        "name": name,
                        "vid": f"{RK_VENDOR_ID:04x}",
                        "pid": f"{pid:04x}",
                        "hid_id": f"0003:0000{RK_VENDOR_ID:04X}:0000{pid:04X}",
                    }
            except Exception:
                pass
        return cls._enumerate_ctypes()

    @staticmethod
    def _enumerate_ctypes() -> Optional[Dict[str, Any]]:
        """Native Win32 SetupAPI + hid.dll discovery fallback (no external DLLs needed)."""
        try:
            import ctypes
            from ctypes import wintypes

            setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
            hid_dll = ctypes.WinDLL("hid", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

            class GUID(ctypes.Structure):
                _fields_ = [
                    ("Data1", wintypes.DWORD),
                    ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8),
                ]

            class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("InterfaceClassGuid", GUID),
                    ("Flags", wintypes.DWORD),
                    ("Reserved", ctypes.c_size_t),
                ]

            class HIDD_ATTRIBUTES(ctypes.Structure):
                _fields_ = [
                    ("Size", wintypes.DWORD),
                    ("VendorID", wintypes.USHORT),
                    ("ProductID", wintypes.USHORT),
                    ("VersionNumber", wintypes.USHORT),
                ]

            class HIDP_CAPS(ctypes.Structure):
                _fields_ = [
                    ("Usage", wintypes.USHORT),
                    ("UsagePage", wintypes.USHORT),
                    ("InputReportByteLength", wintypes.USHORT),
                    ("OutputReportByteLength", wintypes.USHORT),
                    ("FeatureReportByteLength", wintypes.USHORT),
                    ("Reserved", wintypes.USHORT * 17),
                    ("NumberLinkCollectionNodes", wintypes.USHORT),
                    ("NumberInputButtonCaps", wintypes.USHORT),
                    ("NumberInputValueCaps", wintypes.USHORT),
                    ("NumberInputDataIndices", wintypes.USHORT),
                    ("NumberOutputButtonCaps", wintypes.USHORT),
                    ("NumberOutputValueCaps", wintypes.USHORT),
                    ("NumberOutputDataIndices", wintypes.USHORT),
                    ("NumberFeatureButtonCaps", wintypes.USHORT),
                    ("NumberFeatureValueCaps", wintypes.USHORT),
                    ("NumberFeatureDataIndices", wintypes.USHORT),
                ]

            hid_guid = GUID()
            hid_dll.HidD_GetHidGuid(ctypes.byref(hid_guid))
            DIGCF_PRESENT = 0x02
            DIGCF_DEVICEINTERFACE = 0x10
            hdev = setupapi.SetupDiGetClassDevsW(
                ctypes.byref(hid_guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
            )
            INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
            if hdev == INVALID_HANDLE_VALUE:
                return None

            GENERIC_READ = 0x80000000
            GENERIC_WRITE = 0x40000000
            FILE_SHARE_READ = 0x01
            FILE_SHARE_WRITE = 0x02
            OPEN_EXISTING = 3

            try:
                ifdata = SP_DEVICE_INTERFACE_DATA()
                ifdata.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)
                idx = 0
                best: Optional[Dict[str, Any]] = None
                while setupapi.SetupDiEnumDeviceInterfaces(
                    hdev, None, ctypes.byref(hid_guid), idx, ctypes.byref(ifdata)
                ):
                    idx += 1
                    req_len = wintypes.DWORD(0)
                    setupapi.SetupDiGetDeviceInterfaceDetailW(
                        hdev, ctypes.byref(ifdata), None, 0, ctypes.byref(req_len), None
                    )
                    if req_len.value <= 4:
                        continue
                    buf = ctypes.create_string_buffer(req_len.value)
                    # SP_DEVICE_INTERFACE_DETAIL_DATA_W.cbSize is 8 on 64-bit, 6 on 32-bit
                    cb_size = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
                    ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD))[0] = cb_size
                    if not setupapi.SetupDiGetDeviceInterfaceDetailW(
                        hdev, ctypes.byref(ifdata), buf, req_len.value, None, None
                    ):
                        continue
                    dev_path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
                    if f"vid_{RK_VENDOR_ID:04x}" not in dev_path.lower():
                        continue

                    handle = kernel32.CreateFileW(
                        dev_path,
                        GENERIC_READ | GENERIC_WRITE,
                        FILE_SHARE_READ | FILE_SHARE_WRITE,
                        None,
                        OPEN_EXISTING,
                        0,
                        None,
                    )
                    if handle == INVALID_HANDLE_VALUE:
                        continue
                    try:
                        attrs = HIDD_ATTRIBUTES()
                        attrs.Size = ctypes.sizeof(HIDD_ATTRIBUTES)
                        if not hid_dll.HidD_GetAttributes(handle, ctypes.byref(attrs)):
                            continue
                        if attrs.VendorID != RK_VENDOR_ID:
                            continue

                        preparsed = ctypes.c_void_p()
                        feat_len = 0
                        usage_page = 0
                        if hid_dll.HidD_GetPreparsedData(handle, ctypes.byref(preparsed)):
                            try:
                                caps = HIDP_CAPS()
                                hid_dll.HidP_GetCaps(preparsed, ctypes.byref(caps))
                                feat_len = int(caps.FeatureReportByteLength)
                                usage_page = int(caps.UsagePage)
                            finally:
                                hid_dll.HidD_FreePreparsedData(preparsed)

                        candidate = {
                            "path": dev_path,
                            "display_path": dev_path,
                            "name": "Royal Kludge RK61",
                            "vid": f"{attrs.VendorID:04x}",
                            "pid": f"{attrs.ProductID:04x}",
                            "hid_id": f"0003:0000{attrs.VendorID:04X}:0000{attrs.ProductID:04X}",
                        }
                        if feat_len >= BUFFER_SIZE or usage_page >= 0xFF00:
                            return candidate
                        if best is None or "mi_01" in dev_path.lower():
                            best = candidate
                    finally:
                        kernel32.CloseHandle(handle)
                return best
            finally:
                setupapi.SetupDiDestroyDeviceInfoList(hdev)
        except Exception:
            return None

    @classmethod
    def open_handle(cls, dev_path: Any) -> Any:
        hid = cls._try_hidapi_module()
        if hid is not None and hasattr(hid, "device"):
            d = hid.device()
            raw = dev_path if isinstance(dev_path, bytes) else str(dev_path).encode("utf-8")
            d.open_path(raw)
            return ("hidapi", d)

        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateFileW(
            str(dev_path),
            0x80000000 | 0x40000000,
            0x01 | 0x02,
            None,
            3,
            0,
            None,
        )
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
        if handle == INVALID_HANDLE_VALUE:
            raise OSError(f"CreateFileW failed for RK61 device (err={ctypes.get_last_error()})")
        return ("win32", handle)

    @staticmethod
    def write_packets(handle_tuple: Tuple[str, Any], packets: List[List[int]], inter_packet_sleep: float):
        kind, handle = handle_tuple
        if kind == "hidapi":
            for idx, pkt in enumerate(packets):
                res = handle.send_feature_report(bytes(pkt[:BUFFER_SIZE]))
                if res < 0:
                    raise OSError("hidapi send_feature_report failed")
                if len(packets) > 1 and idx + 1 < len(packets):
                    time.sleep(inter_packet_sleep)
            return

        import ctypes
        hid_dll = ctypes.WinDLL("hid", use_last_error=True)
        for idx, pkt in enumerate(packets):
            arr = (ctypes.c_ubyte * BUFFER_SIZE)(*pkt[:BUFFER_SIZE])
            ok = hid_dll.HidD_SetFeature(handle, arr, BUFFER_SIZE)
            if not ok:
                raise OSError(f"HidD_SetFeature failed (err={ctypes.get_last_error()})")
            if len(packets) > 1 and idx + 1 < len(packets):
                time.sleep(inter_packet_sleep)

    @staticmethod
    def close_handle(handle_tuple: Optional[Tuple[str, Any]]):
        if handle_tuple is None:
            return
        kind, handle = handle_tuple
        try:
            if kind == "hidapi":
                handle.close()
            else:
                import ctypes
                ctypes.WinDLL("kernel32").CloseHandle(handle)
        except Exception:
            pass


class Rk61RgbController:
    """Controls Royal Kludge RK61 (258A:00E1) RGB via 0x0A Feature Reports on Linux & Windows."""

    def __init__(self):
        self._hidraw_path: Optional[Any] = None
        self._display_path: str = ""
        self._device_name: str = ""
        self._hid_id: str = ""
        self._vid: str = "258a"
        self._pid: str = "00e1"
        self.detect_device()

    def detect_device(self) -> Optional[Any]:
        self._hidraw_path = None
        self._display_path = ""
        self._device_name = ""
        self._hid_id = ""

        if IS_WINDOWS:
            win_dev = _WinHidBackend.enumerate_rk61()
            if win_dev:
                self._hidraw_path = win_dev["path"]
                self._display_path = win_dev["display_path"]
                self._device_name = win_dev["name"]
                self._hid_id = win_dev["hid_id"]
                self._vid = win_dev["vid"]
                self._pid = win_dev["pid"]
                return self._hidraw_path
            return None

        if IS_LINUX:
            for sys_path in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
                uevent_path = os.path.join(sys_path, "device", "uevent")
                desc_path = os.path.join(sys_path, "device", "report_descriptor")
                if not (os.path.exists(uevent_path) and os.path.exists(desc_path)):
                    continue
                try:
                    with open(uevent_path, "r", encoding="utf-8", errors="replace") as f:
                        ue = f.read()
                    if RK_VENDOR_HEX not in ue.upper():
                        continue
                    with open(desc_path, "rb") as f:
                        rd = f.read()
                    # RK61 lighting interface exposes Report ID 0x0A (64-byte vendor feature report)
                    if b"\x85\x0a" not in rd:
                        continue

                    dev_node = os.path.join("/dev", os.path.basename(sys_path))
                    if os.path.exists(dev_node):
                        self._hidraw_path = dev_node
                        self._display_path = dev_node
                        for line in ue.splitlines():
                            if line.startswith("HID_NAME="):
                                self._device_name = line.split("=", 1)[1].strip()
                            elif line.startswith("HID_ID="):
                                self._hid_id = line.split("=", 1)[1].strip()
                                parts = self._hid_id.split(":")
                                if len(parts) == 3:
                                    self._vid = parts[1][-4:].lower()
                                    self._pid = parts[2][-4:].lower()
                        return self._hidraw_path
                except Exception:
                    continue
        return None

    def get_device_info(self) -> Dict[str, Any]:
        if IS_WINDOWS:
            if not self._hidraw_path:
                self.detect_device()
            available = bool(self._hidraw_path)
            writable = available  # Windows user sessions can open HID feature handles directly
        else:
            if not self._hidraw_path or not os.path.exists(str(self._hidraw_path)):
                self.detect_device()
            available = bool(self._hidraw_path and os.path.exists(str(self._hidraw_path)))
            writable = bool(available and os.access(str(self._hidraw_path), os.R_OK | os.W_OK))
        return {
            "available": available,
            "writable": writable,
            "hidraw_path": self._display_path or (str(self._hidraw_path) if self._hidraw_path else "Not Found"),
            "device_path_obj": self._hidraw_path,
            "device_name": self._device_name or "Royal Kludge RK61",
            "hid_id": self._hid_id or "0003:0000258A:000000E1",
            "vid": self._vid,
            "pid": self._pid,
        }

    @staticmethod
    def build_buffers(cfg: Dict) -> List[List[int]]:
        """Builds 65-byte 0x0A HID Feature Reports matching Rangoli's SinoWealth protocol."""
        mode_bit = max(1, min(21, int(cfg.get("mode_bit", 17))))
        speed = max(1, min(5, int(cfg.get("speed", 3))))
        brightness = max(0, min(5, int(cfg.get("brightness", 5))))
        sleep_lvl = max(1, min(5, int(cfg.get("sleep", 5))))
        random_colors = bool(cfg.get("random_colors", False))
        r, g, b = parse_hex_color(cfg.get("color", "#FF003C"))

        buf = [0] * BUFFER_SIZE
        buf[0] = REPORT_ID
        buf[1] = 0x01
        buf[2] = 0x01
        buf[3] = 0x02
        buf[4] = 0x29
        buf[5] = mode_bit
        buf[6] = 0x00
        buf[7] = speed
        buf[8] = brightness
        buf[9] = _LED_GAMMA[r]
        buf[10] = _LED_GAMMA[g]
        buf[11] = _LED_GAMMA[b]
        buf[12] = 0x01 if random_colors else 0x00
        buf[13] = sleep_lvl
        buffers: List[List[int]] = [buf]

        if mode_bit == 14:
            per_key = cfg.get("per_key", {}) or {}
            scale = brightness / 5.0
            led_full = [0] * (126 * 3)
            for _, b_idx, *_ in RK61_KEYS:
                hex_c = per_key.get(str(b_idx))
                if hex_c:
                    kr, kg, kb = parse_hex_color(hex_c)
                    off = b_idx * 3
                    if off + 2 < len(led_full):
                        led_full[off] = min(255, int(round(_LED_GAMMA[kr] * scale)))
                        led_full[off + 1] = min(255, int(round(_LED_GAMMA[kg] * scale)))
                        led_full[off + 2] = min(255, int(round(_LED_GAMMA[kb] * scale)))

            led_pos = 0
            for i in range(CUSTOM_BUFFERS_COUNT):
                cbuf = [0] * BUFFER_SIZE
                cbuf[0] = REPORT_ID
                cbuf[1] = CUSTOM_BUFFERS_COUNT
                cbuf[2] = i + 1
                if i == 0:
                    cbuf[3] = 0x03
                    cbuf[4] = 0x7E
                    cbuf[5] = 0x01
                    start_idx = 6
                else:
                    start_idx = 3
                for bi in range(start_idx, BUFFER_SIZE):
                    if led_pos < len(led_full):
                        cbuf[bi] = led_full[led_pos]
                        led_pos += 1
                buffers.append(cbuf)

        return buffers

    @staticmethod
    def build_live_frame_buffers(per_key: Dict[str, str], brightness: int = 5) -> List[List[int]]:
        """Builds 7 non-blocking volatile-RAM live RGB reports (0x06 0x00) without EEPROM flash wear or blink."""
        scale = max(0.0, min(1.0, float(brightness) / 5.0))
        rgb = bytearray(126 * 3)
        for _, b_idx, *_ in RK61_KEYS:
            hex_c = per_key.get(str(b_idx))
            if hex_c:
                kr, kg, kb = parse_hex_color(hex_c)
                off = b_idx * 3
                if off + 2 < len(rgb):
                    rgb[off] = min(255, int(round(_LED_GAMMA[kr] * scale)))
                    rgb[off + 1] = min(255, int(round(_LED_GAMMA[kg] * scale)))
                    rgb[off + 2] = min(255, int(round(_LED_GAMMA[kb] * scale)))

        payload = bytes([0x06, 0x00]) + bytes(rgb)
        chunk_size = BUFFER_SIZE - 3  # 62 bytes per 0x0A report
        total = (len(payload) + chunk_size - 1) // chunk_size
        reports: List[List[int]] = []
        for i in range(total):
            rbuf = [0] * BUFFER_SIZE
            rbuf[0] = REPORT_ID
            rbuf[1] = total
            rbuf[2] = i + 1
            chunk = payload[i * chunk_size : (i + 1) * chunk_size]
            for k, val in enumerate(chunk):
                rbuf[3 + k] = val
            reports.append(rbuf)
        return reports

    @staticmethod
    def open_stream_handle(device_path: Any) -> Any:
        if IS_WINDOWS:
            return _WinHidBackend.open_handle(device_path)
        return os.open(str(device_path), os.O_RDWR)

    @staticmethod
    def write_stream_packets(handle: Any, packets: List[List[int]], inter_packet_sleep: float = 0.0015):
        if IS_WINDOWS:
            _WinHidBackend.write_packets(handle, packets, inter_packet_sleep)
            return
        for idx, pkt in enumerate(packets):
            fcntl.ioctl(handle, HIDIOCSFEATURE_65, bytearray(pkt[:BUFFER_SIZE]))
            if len(packets) > 1 and idx + 1 < len(packets):
                time.sleep(inter_packet_sleep)

    @staticmethod
    def close_stream_handle(handle: Any):
        if handle is None:
            return
        if IS_WINDOWS:
            _WinHidBackend.close_handle(handle)
            return
        try:
            os.close(handle)
        except Exception:
            pass

    def send_per_key_frame(self, cfg: Dict, include_header: bool = True) -> Tuple[bool, str]:
        """Streams a live per-key frame directly without admin escalation."""
        buffers = self.build_buffers({**cfg, "mode_bit": 14})
        if not include_header and len(buffers) > 1:
            buffers = buffers[1:]
        return self.send_buffers_direct(buffers)

    def send_buffers_direct(self, buffers: List[List[int]]) -> Tuple[bool, str]:
        info = self.get_device_info()
        if not info["available"]:
            return False, "RK61 USB HID lighting interface (258A:00E1, Report 0x0A) not found. Connect RK61 via USB."
        if not info["writable"]:
            return False, f"No write permission on {info['hidraw_path']}."

        handle = None
        try:
            handle = self.open_stream_handle(info["device_path_obj"])
            self.write_stream_packets(handle, buffers, inter_packet_sleep=0.002)
            return True, "Applied RK61 RGB lighting."
        except Exception as e:
            return False, f"RK61 HID write failed: {e}"
        finally:
            self.close_stream_handle(handle)

    def apply_config(self, cfg: Dict, allow_pkexec: bool = True) -> Tuple[bool, str]:
        info = self.get_device_info()
        if not info["available"]:
            return False, "RK61 USB HID lighting interface (258A with Report 0x0A) not found."

        buffers = self.build_buffers(cfg)
        if info["writable"]:
            return self.send_buffers_direct(buffers)

        if not allow_pkexec or not IS_LINUX:
            return False, f"{info['hidraw_path']} requires udev uaccess or root privileges."

        try:
            res = subprocess.run(
                ["pkexec", "/usr/bin/python3", self._script_path(), "--apply-stdin"],
                input=json.dumps(cfg),
                capture_output=True,
                text=True,
                timeout=30,
            )
            if res.returncode == 0:
                return True, "Applied RK61 RGB lighting (via admin helper)."
            if res.returncode in (126, 127):
                return False, "Authorization canceled."
            return False, (res.stderr or res.stdout or "Failed applying RK61 RGB.").strip()
        except Exception as e:
            return False, str(e)

    @staticmethod
    def _script_path() -> str:
        """Return path to rk61_hid.py for /usr/bin/python3 pkexec helpers, including PyInstaller bundles."""
        base_dir = getattr(sys, "_MEIPASS", None)
        if base_dir:
            bundled = os.path.join(base_dir, "rk61_hid.py")
            if os.path.isfile(bundled):
                return bundled
        return os.path.abspath(__file__)

    def install_udev_rule(self) -> Tuple[bool, str]:
        """Installs Linux uaccess udev rule for passwordless RK61 HID access."""
        if not IS_LINUX:
            return True, "Windows grants user-mode HID access automatically (no udev rule required)."
        info = self.get_device_info()
        vid = info.get("vid", "258a")
        pid = info.get("pid", "00e1")
        try:
            res = subprocess.run(
                ["pkexec", "/usr/bin/python3", self._script_path(), "--install-udev", vid, pid],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if res.returncode == 0:
                self.detect_device()
                return True, res.stdout.strip() or f"Installed udev rule for {vid}:{pid}!"
            if res.returncode in (126, 127):
                return False, "Authorization canceled."
            return False, (res.stderr or res.stdout or "Failed installing udev rule.").strip()
        except Exception as e:
            return False, str(e)

    def install_input_udev_rule(self) -> Tuple[bool, str]:
        """Installs Linux uaccess udev rule for RK61 keyboard event* reading (typing-reactive RGB)."""
        if not IS_LINUX:
            return True, "Windows supports global key polling natively (no udev rule required)."
        info = self.get_device_info()
        vid = info.get("vid", "258a")
        pid = info.get("pid", "00e1")
        try:
            res = subprocess.run(
                ["pkexec", "/usr/bin/python3", self._script_path(), "--install-input-udev", vid, pid],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if res.returncode == 0:
                return True, res.stdout.strip() or f"Installed input udev rule for {vid}:{pid}!"
            if res.returncode in (126, 127):
                return False, "Authorization canceled."
            return False, (res.stderr or res.stdout or "Failed installing input udev rule.").strip()
        except Exception as e:
            return False, str(e)


def _install_input_udev_root(vid: str, pid: str) -> int:
    if not (len(vid) == 4 and len(pid) == 4 and all(c in "0123456789abcdefABCDEF" for c in vid + pid)):
        print("Invalid VID/PID", file=sys.stderr)
        return 1
    vid = vid.lower()
    pid = pid.lower()
    rule = (
        f'# Allow active local user session & wheel group to read RK61 key events for interactive RGB ({vid}:{pid})\n'
        f'SUBSYSTEM=="input", KERNEL=="event*", ATTRS{{idVendor}}=="{vid}", ATTRS{{idProduct}}=="{pid}", MODE="0660", GROUP="wheel", TAG+="uaccess"\n'
    )
    rule_path = "/etc/udev/rules.d/66-rk61-input.rules"
    with open(rule_path, "w", encoding="utf-8") as f:
        f.write(rule)
    os.chmod(rule_path, 0o644)
    subprocess.run(["udevadm", "control", "--reload-rules"], check=False)
    subprocess.run(["udevadm", "trigger", "--subsystem-match=input", "--action=change"], check=False)
    print(f"Installed {rule_path} for {vid}:{pid}. Typing-reactive key events enabled!")
    return 0


def _install_udev_root(vid: str, pid: str) -> int:
    if not (len(vid) == 4 and len(pid) == 4 and all(c in "0123456789abcdefABCDEF" for c in vid + pid)):
        print("Invalid VID/PID", file=sys.stderr)
        return 1
    vid = vid.lower()
    pid = pid.lower()
    old_rule = "/etc/udev/rules.d/99-rk61-rgb.rules"
    if os.path.exists(old_rule):
        try:
            os.remove(old_rule)
        except Exception:
            pass
    rule = (
        f'# Allow active local user session & wheel group to control Royal Kludge RK61 RGB ({vid}:{pid})\n'
        f'# Numbered 65- so it runs BEFORE 70-uaccess.rules / 73-seat-late.rules\n'
        f'SUBSYSTEM=="hidraw", ATTRS{{idVendor}}=="{vid}", ATTRS{{idProduct}}=="{pid}", MODE="0660", GROUP="wheel", TAG+="uaccess"\n'
    )
    rule_path = "/etc/udev/rules.d/65-rk61-rgb.rules"
    with open(rule_path, "w", encoding="utf-8") as f:
        f.write(rule)
    os.chmod(rule_path, 0o644)
    subprocess.run(["udevadm", "control", "--reload-rules"], check=False)
    subprocess.run(["udevadm", "trigger", "--subsystem-match=hidraw", "--action=change"], check=False)
    print(f"Installed {rule_path} for {vid}:{pid}. Passwordless RGB access enabled!")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Royal Kludge RK61 RGB Controller")
    parser.add_argument("--info", action="store_true", help="Print detected RK61 device info")
    parser.add_argument("--apply-stdin", action="store_true", help="Read JSON config from stdin and write HID")
    parser.add_argument("--install-udev", nargs=2, metavar=("VID", "PID"), help="Install Linux udev uaccess rule")
    parser.add_argument("--install-input-udev", nargs=2, metavar=("VID", "PID"), help="Install Linux input event udev rule")
    args = parser.parse_args()

    if args.install_udev:
        return _install_udev_root(args.install_udev[0], args.install_udev[1])
    if args.install_input_udev:
        return _install_input_udev_root(args.install_input_udev[0], args.install_input_udev[1])

    ctrl = Rk61RgbController()
    if args.apply_stdin:
        cfg = json.loads(sys.stdin.read())
        ok, msg = ctrl.send_buffers_direct(ctrl.build_buffers(cfg))
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1

    print(json.dumps({k: v for k, v in ctrl.get_device_info().items() if k != "device_path_obj"}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
