#!/usr/bin/env python3
"""
Royal Kludge RK61 (258A:00E1) Interactive Key-Type & Typing-Reactive RGB Engine
Zero external dependencies:
  - Linux: reads raw 24-byte struct input_event from the RK61 /dev/input/event* node
  - Windows: polls GetAsyncKeyState for the 61 ANSI virtual-key codes via ctypes
Supports 15 interactive modes:
  1. Key-Type Category Flash (Alphas / Numbers / Modifiers / Actions / Punctuation)
  2. Key-Type Ripple Wave (expanding ring colored by pressed key's type)
  3. Key-Type Static Map + Press Pulse (color-coded typing guide)
  4. Key Trail Heat Fade
  5. Typing Crosshair Lasers
  6. WPM Typing Speed Reactor
  7. Modifier Chord Highlight (Ctrl / Shift / Alt / Win)
  8. WASD + Gamer Tactical Reactive
  9. Typing Combo / Streak Meter (resets on Bksp or idle pause)
 10. Music + Typing Hybrid (live audio backdrop + key-press sparks/ripples)
 11. Caps Lock & Ctrl Shortcut HUD (hardware LED + shortcut pair highlights)
 12. Per-App / Game Auto-Profile (auto-switches Coding / Gaming / Browser / Default)
 13. Whack-a-Key Reaction Mini-Game (target key, score bar on row 0, reaction ms)
 14. System Telemetry Edge Bar (live CPU/GPU temps on top row + key-type typing below)
 15. Pomodoro Focus Timer (25m work / 5m break pulse across top row)
"""

import glob
import math
import os
import random
import select
import shutil
import struct
import subprocess
import sys
import time
from collections import deque
from typing import Deque, Dict, List, Optional, Tuple

from PySide6.QtCore import QThread, Signal

from rk61_hid import RK61_KEYS, parse_hex_color, rgb_to_hex

IS_WINDOWS = sys.platform.startswith("win")
IS_LINUX = sys.platform.startswith("linux")

# Build dynamic lookups from RK61_KEYS so key mapping stays coupled to active layout table
LABEL_TO_BINDX: Dict[str, int] = {lbl: b_idx for lbl, b_idx, *_ in RK61_KEYS}
BINDX_TO_LABEL: Dict[int, str] = {b_idx: lbl for lbl, b_idx, *_ in RK61_KEYS}

# Precomputed grid metadata per bIndex: (col 0..13, row 0..4, kx, ky)
_KEY_POS: Dict[int, Tuple[int, int, float, float]] = {}
for _lbl, _bidx, _x1, _y1, _x2, _y2 in RK61_KEYS:
    _cx = (_x1 + _x2) * 0.5
    _cy = (_y1 + _y2) * 0.5
    _col = max(0, min(13, int(round((_cx - 21.0) / 48.0))))
    _row = max(0, min(4, int(round((_cy - 23.0) / 48.0))))
    _kx = (_cx - 355.0) / 238.0
    _ky = (_cy - 119.0) / 238.0
    _KEY_POS[_bidx] = (_col, _row, _kx, _ky)

# Ordered keys in row 0 (Esc, 1..0, -, =, Bksp) and row 4 (bottom)
_NUM_ROW_LABELS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"]
_TOP_ROW_LABELS = ["Esc", "1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "-", "=", "Bksp"]
_GAME_TARGET_LABELS = list("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
_CTRL_SHORTCUT_LABELS = {"C", "V", "X", "Z", "Y", "S", "A", "F", "W", "T", "P", "N", "O", "Q", "R"}

# Semantic key types (categories)
KEY_TYPE_COLORS: Dict[str, Tuple[int, int, int]] = {
    "alpha": (0, 212, 255),      # Cyber Cyan
    "number": (255, 185, 0),     # Amber Gold
    "modifier": (255, 20, 95),   # Hot Crimson / Magenta
    "action": (0, 235, 125),     # Neon Emerald
    "punct": (185, 80, 255),     # Electric Violet
}

_NUMBER_LABELS = {"1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "-", "="}
_MODIFIER_LABELS = {"Tab", "Caps", "Shift", "RShift", "Ctrl", "RCtrl", "Win", "Alt", "RAlt", "Menu", "Fn"}
_ACTION_LABELS = {"Esc", "Bksp", "Enter", "Space"}
_PUNCT_LABELS = {"[", "]", "\\", ";", "'", ",", ".", "/"}
_GAMER_WASD = {"W", "A", "S", "D"}
_GAMER_MODS = {"Space", "Shift", "Ctrl", "Esc", "R", "E", "Q", "F", "1", "2", "3", "4", "5"}


def classify_key_label(label: str) -> str:
    if label in _NUMBER_LABELS:
        return "number"
    if label in _MODIFIER_LABELS:
        return "modifier"
    if label in _ACTION_LABELS:
        return "action"
    if label in _PUNCT_LABELS:
        return "punct"
    return "alpha"


BINDX_TO_TYPE: Dict[int, str] = {b_idx: classify_key_label(lbl) for lbl, b_idx, *_ in RK61_KEYS}

INTERACTIVE_MODES: List[Tuple[str, str]] = [
    ("off", "Off"),
    ("inter_key_type_flash", "Key-Type Category Flash (Alpha/Num/Mod/Action/Punct)"),
    ("inter_key_type_ripple", "Key-Type Ripple Wave (Colored by Key Type)"),
    ("inter_key_type_map", "Key-Type Color Guide + Press Pulse"),
    ("inter_key_heat_fade", "Key Trail Heat Fade"),
    ("inter_crosshair_laser", "Typing Crosshair Lasers"),
    ("inter_wpm_aura", "WPM Typing Speed Reactor"),
    ("inter_combo_hold", "Modifier Chord Highlight (Ctrl/Shift/Alt/Win)"),
    ("inter_mouse_gamer", "WASD + Gamer Tactical Reactive"),
    ("inter_combo_meter", "Typing Combo / Streak Meter (Bksp Resets)"),
    ("inter_music_typing_hybrid", "Music + Typing Hybrid (Audio + Sparks)"),
    ("inter_caps_shortcut_hud", "Caps Lock & Ctrl Shortcut HUD"),
    ("inter_app_auto_profile", "Per-App / Game Auto-Profile"),
    ("inter_whack_a_key", "Whack-a-Key Reaction Mini-Game"),
    ("inter_telemetry_edge", "System Telemetry Edge Bar (CPU/GPU Temps)"),
    ("inter_pomodoro_timer", "Pomodoro Focus Timer (25m / 5m Break)"),
]

# Linux evdev KEY_* -> RK61_KEYS label
EVDEV_TO_LABEL: Dict[int, str] = {
    1: "Esc",
    2: "1", 3: "2", 4: "3", 5: "4", 6: "5", 7: "6", 8: "7", 9: "8", 10: "9", 11: "0",
    12: "-", 13: "=", 14: "Bksp",
    15: "Tab", 16: "Q", 17: "W", 18: "E", 19: "R", 20: "T", 21: "Y", 22: "U", 23: "I", 24: "O", 25: "P",
    26: "[", 27: "]", 43: "\\",
    58: "Caps", 30: "A", 31: "S", 32: "D", 33: "F", 34: "G", 35: "H", 36: "J", 37: "K", 38: "L",
    39: ";", 40: "'", 28: "Enter",
    42: "Shift", 44: "Z", 45: "X", 46: "C", 47: "V", 48: "B", 49: "N", 50: "M",
    51: ",", 52: ".", 53: "/", 54: "RShift",
    29: "Ctrl", 125: "Win", 56: "Alt", 57: "Space",
    100: "RAlt", 127: "Menu", 97: "RCtrl", 464: "Fn",
}

# Windows Virtual Key (VK_*) -> RK61_KEYS label
WIN_VK_TO_LABEL: Dict[int, str] = {
    0x1B: "Esc", 0x08: "Bksp", 0x09: "Tab", 0x14: "Caps", 0x0D: "Enter", 0x20: "Space",
    0xA0: "Shift", 0xA1: "RShift", 0xA2: "Ctrl", 0xA3: "RCtrl",
    0xA4: "Alt", 0xA5: "RAlt", 0x5B: "Win", 0x5D: "Menu",
    0xBD: "-", 0xBB: "=", 0xDB: "[", 0xDD: "]", 0xDC: "\\",
    0xBA: ";", 0xDE: "'", 0xBC: ",", 0xBE: ".", 0xBF: "/",
    **{0x30 + i: str(i) for i in range(10)},
    **{0x41 + i: chr(ord("A") + i) for i in range(26)},
}

_CODING_HINTS = (
    "code", "vscode", "vscodium", "konsole", "kitty", "alacritty", "terminal",
    "wezterm", "nvim", "neovim", "vim", "pycharm", "intellij", "antigravity",
    "zed", "sublime", "cursor", "bash", "zsh", "fish", "tmux", "git",
)
_GAMING_HINTS = (
    "steam", "gamescope", "minecraft", "valorant", "counter-strike", "cs2",
    "cyberpunk", "elden", "gta", "lutris", "heroic", "godot", "unity", "unreal",
    "rocket league", "fortnite", "apex", "overwatch", "dota", "league of legends",
)
_BROWSER_HINTS = (
    "firefox", "chrome", "chromium", "brave", "edge", "zen browser", "vivaldi",
    "spotify", "vlc", "youtube", "discord", "telegram", "slack", "whatsapp",
)


def _temp_color(temp_c: int) -> Tuple[int, int, int]:
    t = max(35.0, min(92.0, float(temp_c)))
    ratio = (t - 35.0) / 57.0
    if ratio < 0.5:
        u = ratio * 2.0
        return (int(255 * u), int(225 - 40 * u), int(140 * (1.0 - u)))
    u = (ratio - 0.5) * 2.0
    return (255, int(185 * (1.0 - u)), int(30 * u))


def find_rk61_input_event_path(vid: str = "258a", pid: str = "00e1") -> Optional[str]:
    """Finds the RK61 keyboard /dev/input/event* path on Linux matching VID:PID."""
    if not IS_LINUX:
        return None
    vid_u = vid.upper().zfill(8)
    pid_u = pid.upper().zfill(8)

    for link in sorted(glob.glob("/dev/input/by-id/*event-kbd")):
        low = link.lower()
        if "sino_wealth" in low or "rk61" in low or vid.lower() in low:
            real = os.path.realpath(link)
            if os.path.exists(real):
                return real

    for ev_sys in sorted(glob.glob("/sys/class/input/event*")):
        uevent = os.path.join(ev_sys, "device", "uevent")
        if not os.path.exists(uevent):
            continue
        try:
            with open(uevent, "r", encoding="utf-8", errors="replace") as f:
                txt = f.read().upper()
            if vid_u not in txt or pid_u not in txt:
                continue
            key_cap_path = os.path.join(ev_sys, "device", "capabilities", "key")
            if os.path.exists(key_cap_path):
                with open(key_cap_path, "r", encoding="utf-8", errors="replace") as f:
                    cap = f.read().strip()
                if cap in ("0", ""):
                    continue
            ev_dev = os.path.join("/dev/input", os.path.basename(ev_sys))
            if os.path.exists(ev_dev):
                return ev_dev
        except Exception:
            continue
    return None


def is_input_event_readable(vid: str = "258a", pid: str = "00e1") -> Tuple[bool, str]:
    if IS_WINDOWS:
        return True, "Windows global key polling ready"
    path = find_rk61_input_event_path(vid, pid)
    if not path:
        return False, "RK61 keyboard input node not found (connect via USB)"
    if os.access(path, os.R_OK):
        return True, path
    return False, f"No read permission on {path}"


def read_system_caps_lock() -> Optional[bool]:
    """Best-effort hardware Caps Lock LED state query across Linux & Windows."""
    if IS_WINDOWS:
        try:
            import ctypes
            return bool(ctypes.WinDLL("user32").GetKeyState(0x14) & 0x0001)
        except Exception:
            return None
    if IS_LINUX:
        for p in sorted(glob.glob("/sys/class/leds/*capslock*/brightness")):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    if int(f.read().strip()) > 0:
                        return True
            except Exception:
                continue
        return False
    return None


def query_active_window_title() -> str:
    """Best-effort active window title query (short timeout, never blocks UI)."""
    if IS_WINDOWS:
        try:
            import ctypes
            user32 = ctypes.WinDLL("user32")
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return ""
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return ""
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            return buf.value
        except Exception:
            return ""
    if IS_LINUX and shutil.which("xdotool"):
        try:
            res = subprocess.run(
                ["xdotool", "getactivewindow", "getwindowname"],
                capture_output=True,
                text=True,
                timeout=0.18,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        except Exception:
            pass
    return ""


class KeyEventWorker(QThread):
    """Non-blocking background listener emitting live RK61 key press/release events."""

    key_event = Signal(int, str, str, bool)  # (bIndex, label, key_type, is_press)
    status_ready = Signal(str)
    error_signal = Signal(str)

    def __init__(self, vid: str = "258a", pid: str = "00e1", parent=None):
        super().__init__(parent)
        self._vid = vid
        self._pid = pid
        self._running = True

    def stop(self):
        self._running = False
        self.wait(1200)

    def _run_windows(self):
        try:
            import ctypes
            user32 = ctypes.WinDLL("user32", use_last_error=True)
        except Exception as e:
            self.error_signal.emit(f"Win32 key listener unavailable: {e}")
            return
        self.status_ready.emit("listening")
        pressed: Dict[int, bool] = {}
        while self._running:
            for vk, lbl in WIN_VK_TO_LABEL.items():
                b_idx = LABEL_TO_BINDX.get(lbl)
                if b_idx is None:
                    continue
                down = bool(user32.GetAsyncKeyState(vk) & 0x8000)
                prev = pressed.get(vk, False)
                if down != prev:
                    pressed[vk] = down
                    self.key_event.emit(b_idx, lbl, classify_key_label(lbl), down)
            time.sleep(0.016)

    def run(self):
        if IS_WINDOWS:
            self._run_windows()
            return
        if not IS_LINUX:
            self.error_signal.emit("Global key capture not supported on this OS")
            return

        ev_fmt = "llHHi"
        ev_size = struct.calcsize(ev_fmt)
        while self._running:
            path = find_rk61_input_event_path(self._vid, self._pid)
            if not path:
                self.error_signal.emit("RK61 USB input device not found")
                return
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except PermissionError:
                self.error_signal.emit(f"Permission needed on {path}")
                return
            except Exception as e:
                self.error_signal.emit(str(e))
                return

            self.status_ready.emit(f"listening:{path}")
            buf = bytearray()
            try:
                while self._running:
                    rlist, _, _ = select.select([fd], [], [], 0.15)
                    if not rlist:
                        continue
                    try:
                        chunk = os.read(fd, ev_size * 16)
                    except BlockingIOError:
                        continue
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf.extend(chunk)
                    while len(buf) >= ev_size:
                        raw = bytes(buf[:ev_size])
                        del buf[:ev_size]
                        _sec, _usec, ev_type, code, value = struct.unpack(ev_fmt, raw)
                        if ev_type != 1 or value == 2:
                            continue
                        lbl = EVDEV_TO_LABEL.get(code)
                        if not lbl:
                            continue
                        b_idx = LABEL_TO_BINDX.get(lbl)
                        if b_idx is not None:
                            self.key_event.emit(b_idx, lbl, classify_key_label(lbl), value == 1)
            finally:
                try:
                    os.close(fd)
                except Exception:
                    pass
            if self._running:
                time.sleep(0.35)


class InteractiveRgbEngine:
    """Maintains live keypress state, categories, ripples, combo, HUD, game, app profiles & timer."""

    def __init__(self):
        self.pressed: Dict[int, str] = {}
        self.key_heat: Dict[int, Tuple[float, Tuple[int, int, int]]] = {}
        self.type_heat: Dict[str, float] = {k: 0.0 for k in KEY_TYPE_COLORS}
        self.ripples: Deque[Tuple[float, float, float, Tuple[int, int, int]]] = deque(maxlen=10)
        self.crosshairs: Deque[Tuple[int, int, float, Tuple[int, int, int]]] = deque(maxlen=6)
        self.press_times: Deque[float] = deque(maxlen=60)
        self.recent_labels: Deque[Tuple[float, str]] = deque(maxlen=32)
        self.last_press_type: str = "alpha"
        self.last_press_t: float = 0.0

        # Typing Combo / Streak state
        self.combo_count: int = 0
        self.combo_best: int = 0
        self.combo_reset_flash_t: float = 0.0
        self.combo_milestone_t: float = 0.0

        # Caps Lock state (fallback toggled manually if OS LED unreadable)
        self._caps_manual: bool = False
        self._caps_cached: bool = False
        self._caps_checked_t: float = 0.0

        # Per-App Auto-Profile cache
        self._app_profile: str = "default"
        self._app_title: str = ""
        self._app_checked_t: float = 0.0

        # Whack-a-Key mini-game state
        self.game_target_bidx: int = LABEL_TO_BINDX.get("G", 33)
        self.game_target_t: float = time.monotonic()
        self.game_score: int = 0
        self.game_best: int = 0
        self.game_last_ms: int = 0
        self.game_hit_bidx: Optional[int] = None
        self.game_hit_t: float = 0.0
        self.game_wrong_bidx: Optional[int] = None
        self.game_wrong_t: float = 0.0

        # Pomodoro timer state (25 min work / 5 min break)
        self.pomo_work_sec: float = 25.0 * 60.0
        self.pomo_break_sec: float = 5.0 * 60.0
        self.pomo_started_t: float = time.monotonic()

    def reset(self):
        self.pressed.clear()
        self.key_heat.clear()
        for k in self.type_heat:
            self.type_heat[k] = 0.0
        self.ripples.clear()
        self.crosshairs.clear()
        self.press_times.clear()
        self.recent_labels.clear()
        self.combo_count = 0
        self.combo_reset_flash_t = 0.0
        self.combo_milestone_t = 0.0

    def reset_game(self, now: Optional[float] = None):
        t_now = time.monotonic() if now is None else now
        self.game_score = 0
        self.game_last_ms = 0
        self.game_wrong_bidx = None
        self.game_hit_bidx = None
        self._pick_new_game_target(t_now)

    def reset_pomodoro(self, now: Optional[float] = None):
        self.pomo_started_t = time.monotonic() if now is None else now

    def _pick_new_game_target(self, now: float):
        candidates = [LABEL_TO_BINDX[l] for l in _GAME_TARGET_LABELS if l in LABEL_TO_BINDX]
        if len(candidates) > 1 and self.game_target_bidx in candidates:
            candidates.remove(self.game_target_bidx)
        self.game_target_bidx = random.choice(candidates)
        self.game_target_t = now

    def register_key_event(self, b_idx: int, label: str, key_type: str, is_press: bool, now: Optional[float] = None):
        t_now = time.monotonic() if now is None else now
        if not is_press:
            self.pressed.pop(b_idx, None)
            return

        self.pressed[b_idx] = label
        self.last_press_type = key_type
        self.last_press_t = t_now
        self.press_times.append(t_now)
        self.recent_labels.append((t_now, label))

        if label == "Caps":
            self._caps_manual = not self._caps_manual
            self._caps_checked_t = 0.0  # force re-read LED on next frame

        # Combo / Streak updates
        if label == "Bksp":
            if self.combo_count > 0:
                self.combo_reset_flash_t = t_now
            self.combo_count = 0
        elif key_type != "modifier":
            self.combo_count += 1
            if self.combo_count > self.combo_best:
                self.combo_best = self.combo_count
            if self.combo_count in (10, 20, 30, 50) or (self.combo_count > 50 and self.combo_count % 25 == 0):
                self.combo_milestone_t = t_now

        # Whack-a-Key mini-game check
        if b_idx == self.game_target_bidx:
            self.game_last_ms = max(1, int(round((t_now - self.game_target_t) * 1000.0)))
            self.game_score += 1
            if self.game_score > self.game_best:
                self.game_best = self.game_score
            self.game_hit_bidx = b_idx
            self.game_hit_t = t_now
            self._pick_new_game_target(t_now)
        elif key_type in ("alpha", "number"):
            self.game_wrong_bidx = b_idx
            self.game_wrong_t = t_now
            self.game_score = 0

        kcol = KEY_TYPE_COLORS.get(key_type, (0, 212, 255))
        self.key_heat[b_idx] = (t_now, kcol)
        self.type_heat[key_type] = 1.0

        pos = _KEY_POS.get(b_idx)
        if pos is not None:
            col, row, kx, ky = pos
            self.ripples.append((kx, ky, t_now, kcol))
            self.crosshairs.append((col, row, t_now, kcol))

    def get_wpm(self, now: Optional[float] = None) -> float:
        t_now = time.monotonic() if now is None else now
        while self.press_times and (t_now - self.press_times[0]) > 6.0:
            self.press_times.popleft()
        return (len(self.press_times) / 6.0) * 12.0

    def _get_caps_on(self, now: float) -> bool:
        if now - self._caps_checked_t >= 0.35:
            self._caps_checked_t = now
            led = read_system_caps_lock()
            if led is not None:
                self._caps_cached = led
                self._caps_manual = led
            else:
                self._caps_cached = self._caps_manual
        return self._caps_cached

    def _get_app_profile(self, now: float) -> str:
        if now - self._app_checked_t >= 1.2:
            self._app_checked_t = now
            title = query_active_window_title()
            self._app_title = title
            low = title.lower()
            if any(h in low for h in _GAMING_HINTS):
                self._app_profile = "gaming"
            elif any(h in low for h in _CODING_HINTS):
                self._app_profile = "coding"
            elif any(h in low for h in _BROWSER_HINTS):
                self._app_profile = "browser"
            elif title:
                self._app_profile = "default"
            else:
                # Fallback heuristic on Wayland when compositor hides active window title
                recent = [lbl for t, lbl in self.recent_labels if now - t <= 8.0]
                if len(recent) >= 4:
                    wasd_ratio = sum(1 for l in recent if l in _GAMER_WASD or l in ("Space", "Shift", "Ctrl")) / len(recent)
                    punct_ratio = sum(1 for l in recent if l in _PUNCT_LABELS or l in ("Tab", "Bksp", "Enter")) / len(recent)
                    if wasd_ratio >= 0.55:
                        self._app_profile = "gaming"
                    elif punct_ratio >= 0.25:
                        self._app_profile = "coding"
                    else:
                        self._app_profile = "default"
        return self._app_profile

    def _active_modifier_kind(self) -> Optional[str]:
        labels = set(self.pressed.values())
        if "Ctrl" in labels or "RCtrl" in labels:
            return "ctrl"
        if "Shift" in labels or "RShift" in labels:
            return "shift"
        if "Alt" in labels or "RAlt" in labels:
            return "alt"
        if "Win" in labels:
            return "win"
        return None

    def get_status_summary(self, mode: str, now: Optional[float] = None) -> str:
        t_now = time.monotonic() if now is None else now
        if mode == "inter_combo_meter":
            return f"Combo: {self.combo_count} (Best {self.combo_best})"
        if mode == "inter_caps_shortcut_hud":
            caps = "CAPS ON" if self._get_caps_on(t_now) else "caps off"
            mod = self._active_modifier_kind()
            return f"{caps} • {mod.upper() + ' held' if mod else 'Shortcut HUD'}"
        if mode == "inter_app_auto_profile":
            prof = self._get_app_profile(t_now)
            return f"Profile: {prof.upper()}"
        if mode == "inter_whack_a_key":
            tgt = BINDX_TO_LABEL.get(self.game_target_bidx, "?")
            ms = f"{self.game_last_ms}ms" if self.game_last_ms else "--"
            return f"Hit [{tgt}] • Score {self.game_score} (Best {self.game_best} • {ms})"
        if mode == "inter_pomodoro_timer":
            cycle = self.pomo_work_sec + self.pomo_break_sec
            pos = (t_now - self.pomo_started_t) % cycle
            if pos < self.pomo_work_sec:
                rem = int(self.pomo_work_sec - pos)
                return f"Focus {rem // 60:02d}:{rem % 60:02d}"
            rem = int(cycle - pos)
            return f"BREAK {rem // 60:02d}:{rem % 60:02d}"
        if mode == "inter_music_typing_hybrid":
            return f"Hybrid • {int(round(self.get_wpm(t_now)))} WPM"
        return f"{self.last_press_type} • {int(round(self.get_wpm(t_now)))} WPM"

    def compute_frame(
        self,
        mode: str,
        now: Optional[float] = None,
        music_frame: Optional[Dict[str, str]] = None,
        cpu_temp: int = 55,
        gpu_temp: int = 50,
    ) -> Dict[str, str]:
        t_now = time.monotonic() if now is None else now
        per_key: Dict[str, str] = {}

        while self.ripples and (t_now - self.ripples[0][2]) > 1.05:
            self.ripples.popleft()
        while self.crosshairs and (t_now - self.crosshairs[0][2]) > 0.65:
            self.crosshairs.popleft()

        dt_since_press = max(0.0, t_now - self.last_press_t)
        if self.combo_count > 0 and dt_since_press > 2.8:
            self.combo_count = 0

        type_lvls: Dict[str, float] = {}
        for kt in KEY_TYPE_COLORS:
            v = max(0.0, self.type_heat.get(kt, 0.0) - 0.055)
            self.type_heat[kt] = v
            type_lvls[kt] = v

        if mode == "inter_key_type_flash":
            for _lbl, b_idx, *_ in RK61_KEYS:
                kt = BINDX_TO_TYPE[b_idx]
                base = KEY_TYPE_COLORS[kt]
                cat_v = type_lvls.get(kt, 0.0)
                if b_idx in self.pressed:
                    per_key[str(b_idx)] = "#FFFFFF"
                    continue
                k_v = max(0.0, 1.0 - (t_now - self.key_heat[b_idx][0]) / 0.55) if b_idx in self.key_heat else 0.0
                lvl = max(0.08, cat_v * 0.85, k_v)
                per_key[str(b_idx)] = rgb_to_hex((int(base[0] * lvl), int(base[1] * lvl), int(base[2] * lvl)))
            return per_key

        if mode == "inter_key_type_map":
            for _lbl, b_idx, *_ in RK61_KEYS:
                kt = BINDX_TO_TYPE[b_idx]
                base = KEY_TYPE_COLORS[kt]
                if b_idx in self.pressed:
                    per_key[str(b_idx)] = "#FFFFFF"
                    continue
                age = (t_now - self.key_heat[b_idx][0]) if b_idx in self.key_heat else 99.0
                pulse = max(0.0, 1.0 - age / 0.45)
                lvl = min(1.0, 0.28 + type_lvls.get(kt, 0.0) * 0.28 + pulse * 0.72)
                per_key[str(b_idx)] = rgb_to_hex((int(base[0] * lvl), int(base[1] * lvl), int(base[2] * lvl)))
            return per_key

        if mode == "inter_key_type_ripple":
            for _lbl, b_idx, *_ in RK61_KEYS:
                kx, ky = _KEY_POS[b_idx][2], _KEY_POS[b_idx][3]
                r_acc = g_acc = b_acc = 0.0
                for rx, ry, rt, rcol in self.ripples:
                    age = t_now - rt
                    if 0.0 <= age <= 1.0:
                        radius = age * 2.15
                        ring = max(0.0, 1.0 - abs(math.hypot(kx - rx, ky - ry) - radius) / 0.28) * max(0.0, 1.0 - age)
                        r_acc = max(r_acc, rcol[0] * ring)
                        g_acc = max(g_acc, rcol[1] * ring)
                        b_acc = max(b_acc, rcol[2] * ring)
                if b_idx in self.pressed:
                    kc = KEY_TYPE_COLORS[BINDX_TO_TYPE[b_idx]]
                    r_acc, g_acc, b_acc = max(r_acc, kc[0]), max(g_acc, kc[1]), max(b_acc, kc[2])
                per_key[str(b_idx)] = "#000000" if max(r_acc, g_acc, b_acc) < 8 else rgb_to_hex((int(min(255, r_acc)), int(min(255, g_acc)), int(min(255, b_acc))))
            return per_key

        if mode == "inter_key_heat_fade":
            for _lbl, b_idx, *_ in RK61_KEYS:
                if b_idx in self.pressed:
                    per_key[str(b_idx)] = "#FFFFFF"
                    continue
                heat = self.key_heat.get(b_idx)
                if not heat:
                    per_key[str(b_idx)] = "#000000"
                    continue
                ht, hcol = heat
                lvl = max(0.0, 1.0 - (t_now - ht) / 1.15)
                per_key[str(b_idx)] = "#000000" if lvl <= 0.03 else rgb_to_hex((int(hcol[0] * lvl), int(hcol[1] * lvl), int(hcol[2] * lvl)))
            return per_key

        if mode == "inter_crosshair_laser":
            for _lbl, b_idx, *_ in RK61_KEYS:
                col, row = _KEY_POS[b_idx][0], _KEY_POS[b_idx][1]
                r_acc = g_acc = b_acc = 0.0
                for cx, cy, ct, ccol in self.crosshairs:
                    fade = max(0.0, 1.0 - (t_now - ct) / 0.60)
                    if col == cx and row == cy:
                        r_acc = g_acc = b_acc = 255.0 * fade
                    elif col == cx or row == cy:
                        r_acc = max(r_acc, ccol[0] * fade)
                        g_acc = max(g_acc, ccol[1] * fade)
                        b_acc = max(b_acc, ccol[2] * fade)
                per_key[str(b_idx)] = "#000000" if max(r_acc, g_acc, b_acc) < 8 else rgb_to_hex((int(min(255, r_acc)), int(min(255, g_acc)), int(min(255, b_acc))))
            return per_key

        if mode == "inter_wpm_aura":
            ratio = max(0.0, min(1.0, self.get_wpm(t_now) / 110.0))
            if ratio < 0.4:
                base = (0, int(130 + 125 * (ratio / 0.4)), 255)
            elif ratio < 0.75:
                t = (ratio - 0.4) / 0.35
                base = (int(255 * t), int(255 - 70 * t), int(255 * (1.0 - t)))
            else:
                t = (ratio - 0.75) / 0.25
                base = (255, int(185 * (1.0 - t)), int(40 * t))
            wave_speed = 0.9 + ratio * 4.5
            for _lbl, b_idx, *_ in RK61_KEYS:
                if b_idx in self.pressed:
                    per_key[str(b_idx)] = "#FFFFFF"
                    continue
                col, row = _KEY_POS[b_idx][0], _KEY_POS[b_idx][1]
                pulse = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(t_now * wave_speed - col * 0.45 + row * 0.2))
                lvl = min(1.0, (0.14 + 0.72 * ratio) * pulse)
                per_key[str(b_idx)] = rgb_to_hex((int(base[0] * lvl), int(base[1] * lvl), int(base[2] * lvl)))
            return per_key

        if mode == "inter_combo_hold":
            mod_kind = self._active_modifier_kind()
            tint_map = {
                "ctrl": (255, 25, 80),
                "shift": (0, 215, 255),
                "alt": (255, 185, 0),
                "win": (180, 65, 255),
            }
            mod_tint = tint_map.get(mod_kind or "")
            for _lbl, b_idx, *_ in RK61_KEYS:
                kt = BINDX_TO_TYPE[b_idx]
                if b_idx in self.pressed:
                    per_key[str(b_idx)] = "#FFFFFF"
                elif mod_tint is not None:
                    lvl = 0.72 if kt == "modifier" else 0.32
                    per_key[str(b_idx)] = rgb_to_hex((int(mod_tint[0] * lvl), int(mod_tint[1] * lvl), int(mod_tint[2] * lvl)))
                elif kt == "modifier":
                    c = KEY_TYPE_COLORS["modifier"]
                    per_key[str(b_idx)] = rgb_to_hex((int(c[0] * 0.35), int(c[1] * 0.35), int(c[2] * 0.35)))
                else:
                    per_key[str(b_idx)] = rgb_to_hex((16, 26, 48))
            return per_key

        if mode == "inter_combo_meter":
            # Fighting-game streak meter along bottom row (row 4) + key sparks above + milestone/reset flash
            ratio = min(1.0, self.combo_count / 30.0)
            reset_flash = max(0.0, 1.0 - (t_now - self.combo_reset_flash_t) / 0.38)
            mile_flash = max(0.0, 1.0 - (t_now - self.combo_milestone_t) / 0.45)
            fill_cols = ratio * 14.0
            for _lbl, b_idx, *_ in RK61_KEYS:
                col, row = _KEY_POS[b_idx][0], _KEY_POS[b_idx][1]
                if b_idx in self.pressed:
                    per_key[str(b_idx)] = "#FFFFFF"
                    continue
                if reset_flash > 0.08:
                    per_key[str(b_idx)] = rgb_to_hex((int(255 * reset_flash), int(20 * reset_flash), int(40 * reset_flash)))
                    continue
                if row == 4:
                    if col <= fill_cols and self.combo_count > 0:
                        t_c = col / 13.0
                        if t_c < 0.4:
                            c = (0, 225, 255)
                        elif t_c < 0.72:
                            c = (0, 240, 110)
                        elif t_c < 0.9:
                            c = (255, 195, 0)
                        else:
                            c = (255, 25, 70)
                        per_key[str(b_idx)] = rgb_to_hex(c)
                    else:
                        per_key[str(b_idx)] = "#101624"
                else:
                    age = (t_now - self.key_heat[b_idx][0]) if b_idx in self.key_heat else 99.0
                    k_v = max(0.0, 1.0 - age / 0.65)
                    if mile_flash > 0.05:
                        per_key[str(b_idx)] = rgb_to_hex((int(255 * mile_flash), int(215 * mile_flash), int(60 * mile_flash)))
                    elif k_v > 0.04:
                        hc = KEY_TYPE_COLORS[BINDX_TO_TYPE[b_idx]]
                        per_key[str(b_idx)] = rgb_to_hex((int(hc[0] * k_v), int(hc[1] * k_v), int(hc[2] * k_v)))
                    else:
                        per_key[str(b_idx)] = "#000000"
            return per_key

        if mode == "inter_music_typing_hybrid":
            base_map = music_frame or {}
            for _lbl, b_idx, *_ in RK61_KEYS:
                ks = str(b_idx)
                br, bg, bb = parse_hex_color(base_map.get(ks, "#000000")) if base_map.get(ks, "#000000") != "#000000" else (0, 0, 0)
                if b_idx in self.pressed:
                    per_key[ks] = "#FFFFFF"
                    continue
                kx, ky = _KEY_POS[b_idx][2], _KEY_POS[b_idx][3]
                r_acc, g_acc, b_acc = float(br), float(bg), float(bb)
                for rx, ry, rt, rcol in self.ripples:
                    age = t_now - rt
                    if 0.0 <= age <= 0.72:
                        ring = max(0.0, 1.0 - abs(math.hypot(kx - rx, ky - ry) - age * 2.2) / 0.28) * (1.0 - age / 0.72)
                        # Bright white-tinted overlay so typing pops clearly on top of live music
                        r_acc = max(r_acc, (rcol[0] * 0.55 + 255 * 0.45) * ring)
                        g_acc = max(g_acc, (rcol[1] * 0.55 + 255 * 0.45) * ring)
                        b_acc = max(b_acc, (rcol[2] * 0.55 + 255 * 0.45) * ring)
                per_key[ks] = rgb_to_hex((int(min(255, r_acc)), int(min(255, g_acc)), int(min(255, b_acc))))
            return per_key

        if mode == "inter_caps_shortcut_hud":
            caps_on = self._get_caps_on(t_now)
            mod_kind = self._active_modifier_kind()
            pulse_caps = 0.55 + 0.45 * math.sin(t_now * 6.5)
            for lbl, b_idx, *_ in RK61_KEYS:
                col, row = _KEY_POS[b_idx][0], _KEY_POS[b_idx][1]
                if b_idx in self.pressed:
                    per_key[str(b_idx)] = "#FFFFFF"
                elif mod_kind == "ctrl" and lbl in _CTRL_SHORTCUT_LABELS:
                    per_key[str(b_idx)] = "#00F5D4" if lbl in ("C", "V", "X", "Z", "S") else "#FFD000"
                elif mod_kind == "ctrl":
                    per_key[str(b_idx)] = "#2B0C18" if BINDX_TO_TYPE[b_idx] == "modifier" else "#090E18"
                elif caps_on and (lbl == "Caps" or row == 0):
                    per_key[str(b_idx)] = rgb_to_hex((int(255 * pulse_caps), int(90 * pulse_caps), 0))
                elif mod_kind is not None:
                    tc = {"shift": (0, 200, 255), "alt": (255, 185, 0), "win": (185, 70, 255)}.get(mod_kind, (0, 200, 255))
                    lvl = 0.85 if BINDX_TO_TYPE[b_idx] == "modifier" else 0.20
                    per_key[str(b_idx)] = rgb_to_hex((int(tc[0] * lvl), int(tc[1] * lvl), int(tc[2] * lvl)))
                else:
                    kt = BINDX_TO_TYPE[b_idx]
                    c = KEY_TYPE_COLORS[kt]
                    age = (t_now - self.key_heat[b_idx][0]) if b_idx in self.key_heat else 99.0
                    flash = max(0.0, 1.0 - age / 0.45)
                    lvl = min(1.0, 0.20 + 0.80 * flash)
                    per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
            return per_key

        if mode == "inter_app_auto_profile":
            prof = self._get_app_profile(t_now)
            for lbl, b_idx, *_ in RK61_KEYS:
                if b_idx in self.pressed:
                    per_key[str(b_idx)] = "#FFFFFF"
                    continue
                age = (t_now - self.key_heat[b_idx][0]) if b_idx in self.key_heat else 99.0
                flash = max(0.0, 1.0 - age / 0.45)
                if prof == "gaming":
                    if lbl in _GAMER_WASD:
                        c = (255, 0, 60); base_l = 0.78
                    elif lbl in _GAMER_MODS:
                        c = (0, 220, 255); base_l = 0.50
                    else:
                        c = (20, 28, 48); base_l = 0.40
                elif prof == "coding":
                    kt = BINDX_TO_TYPE[b_idx]
                    if kt == "punct":
                        c = (200, 75, 255); base_l = 0.62
                    elif kt == "action":
                        c = (0, 235, 130); base_l = 0.55
                    elif kt == "number":
                        c = (255, 185, 0); base_l = 0.48
                    elif kt == "modifier":
                        c = (255, 45, 95); base_l = 0.36
                    else:
                        c = (0, 175, 255); base_l = 0.26
                elif prof == "browser":
                    if lbl in ("Space", "Enter", "Esc", "Bksp"):
                        c = (255, 45, 160); base_l = 0.65
                    elif lbl in ("Tab", "Ctrl", "Alt"):
                        c = (0, 240, 220); base_l = 0.52
                    else:
                        c = (28, 95, 155); base_l = 0.28
                else:
                    c = KEY_TYPE_COLORS[BINDX_TO_TYPE[b_idx]]
                    base_l = 0.28
                lvl = min(1.0, base_l + flash * 0.72)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
            return per_key

        if mode == "inter_whack_a_key":
            pulse = 0.65 + 0.35 * math.sin(t_now * 9.0)
            hit_fade = max(0.0, 1.0 - (t_now - self.game_hit_t) / 0.32) if self.game_hit_bidx is not None else 0.0
            wrong_fade = max(0.0, 1.0 - (t_now - self.game_wrong_t) / 0.38) if self.game_wrong_bidx is not None else 0.0
            score_mod = self.game_score % 10
            tier = self.game_score // 10
            tier_cols = ((0, 235, 120), (0, 215, 255), (255, 195, 0), (255, 35, 160))
            sc_col = tier_cols[tier % len(tier_cols)]
            for lbl, b_idx, *_ in RK61_KEYS:
                if b_idx == self.game_target_bidx:
                    per_key[str(b_idx)] = rgb_to_hex((int(60 * pulse), int(255 * pulse), int(95 * pulse)))
                elif b_idx == self.game_hit_bidx and hit_fade > 0.05:
                    per_key[str(b_idx)] = rgb_to_hex((int(255 * hit_fade), int(255 * hit_fade), int(120 * hit_fade)))
                elif b_idx == self.game_wrong_bidx and wrong_fade > 0.05:
                    per_key[str(b_idx)] = rgb_to_hex((int(255 * wrong_fade), 0, int(20 * wrong_fade)))
                elif lbl in _NUM_ROW_LABELS:
                    ni = _NUM_ROW_LABELS.index(lbl)
                    per_key[str(b_idx)] = rgb_to_hex(sc_col) if ni < score_mod or (self.game_score > 0 and score_mod == 0) else "#0E1422"
                else:
                    per_key[str(b_idx)] = "#000000"
            return per_key

        if mode == "inter_telemetry_edge":
            # Row 0: Left 7 keys = CPU temp bar (Esc, 1..6), Right 7 keys = GPU temp bar (7..0, -, =, Bksp)
            cpu_fill = max(0.0, min(1.0, (cpu_temp - 35.0) / 55.0)) * 7.0
            gpu_fill = max(0.0, min(1.0, (gpu_temp - 35.0) / 55.0)) * 7.0
            cpu_col = _temp_color(cpu_temp)
            gpu_col = _temp_color(gpu_temp)
            for lbl, b_idx, *_ in RK61_KEYS:
                if lbl in _TOP_ROW_LABELS:
                    ti = _TOP_ROW_LABELS.index(lbl)
                    if ti < 7:
                        per_key[str(b_idx)] = rgb_to_hex(cpu_col) if ti < cpu_fill else "#0C1220"
                    else:
                        gi = ti - 7
                        per_key[str(b_idx)] = rgb_to_hex(gpu_col) if gi < gpu_fill else "#0C1220"
                    continue
                if b_idx in self.pressed:
                    per_key[str(b_idx)] = "#FFFFFF"
                    continue
                age = (t_now - self.key_heat[b_idx][0]) if b_idx in self.key_heat else 99.0
                k_v = max(0.0, 1.0 - age / 0.60)
                if k_v > 0.04:
                    c = KEY_TYPE_COLORS[BINDX_TO_TYPE[b_idx]]
                    per_key[str(b_idx)] = rgb_to_hex((int(c[0] * k_v), int(c[1] * k_v), int(c[2] * k_v)))
                else:
                    per_key[str(b_idx)] = "#000000"
            return per_key

        if mode == "inter_pomodoro_timer":
            cycle = self.pomo_work_sec + self.pomo_break_sec
            pos = (t_now - self.pomo_started_t) % cycle
            if pos < self.pomo_work_sec:
                prog = pos / self.pomo_work_sec  # 0..1
                filled = prog * len(_NUM_ROW_LABELS)
                bar_col = (0, 235, 115) if prog < 0.70 else ((255, 185, 0) if prog < 0.90 else (255, 45, 70))
                breath = 0.25 + 0.15 * math.sin(t_now * 1.4)
                for lbl, b_idx, *_ in RK61_KEYS:
                    if b_idx in self.pressed:
                        per_key[str(b_idx)] = "#FFFFFF"
                    elif lbl in _NUM_ROW_LABELS:
                        ni = _NUM_ROW_LABELS.index(lbl)
                        per_key[str(b_idx)] = rgb_to_hex(bar_col) if ni <= filled else "#0F1626"
                    else:
                        age = (t_now - self.key_heat[b_idx][0]) if b_idx in self.key_heat else 99.0
                        kv = max(0.0, 1.0 - age / 0.45)
                        if kv > 0.05:
                            per_key[str(b_idx)] = rgb_to_hex((int(bar_col[0] * kv), int(bar_col[1] * kv), int(bar_col[2] * kv)))
                        else:
                            per_key[str(b_idx)] = rgb_to_hex((int(bar_col[0] * breath * 0.45), int(bar_col[1] * breath * 0.45), int(bar_col[2] * breath * 0.45)))
            else:
                # Break phase: calm pulsing cyan/rose reminder on top row + edges
                p = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(t_now * 4.5))
                br_col = (0, 235, 255) if int(t_now * 1.5) % 2 == 0 else (255, 40, 120)
                for lbl, b_idx, *_ in RK61_KEYS:
                    col, row = _KEY_POS[b_idx][0], _KEY_POS[b_idx][1]
                    if row == 0 or row == 4 or col == 0 or col == 13 or b_idx in self.pressed:
                        per_key[str(b_idx)] = rgb_to_hex((int(br_col[0] * p), int(br_col[1] * p), int(br_col[2] * p)))
                    else:
                        per_key[str(b_idx)] = "#000000"
            return per_key

        # inter_mouse_gamer: WASD + tactical mods + press burst
        for lbl, b_idx, *_ in RK61_KEYS:
            if b_idx in self.pressed:
                per_key[str(b_idx)] = "#FFFFFF"
                continue
            age = (t_now - self.key_heat[b_idx][0]) if b_idx in self.key_heat else 99.0
            flash = max(0.0, 1.0 - age / 0.50)
            if lbl in _GAMER_WASD:
                c = (255, 0, 60)
                lvl = min(1.0, 0.72 + 0.28 * flash)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
            elif lbl in _GAMER_MODS:
                c = (0, 212, 255)
                lvl = min(1.0, 0.45 + 0.55 * flash)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
            elif flash > 0.04:
                c = KEY_TYPE_COLORS[BINDX_TO_TYPE[b_idx]]
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * flash), int(c[1] * flash), int(c[2] * flash)))
            else:
                per_key[str(b_idx)] = rgb_to_hex((10, 16, 30)) if dt_since_press < 3.0 else "#000000"
        return per_key
