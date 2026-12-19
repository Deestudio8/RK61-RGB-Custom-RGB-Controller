#!/usr/bin/env python3
"""
RK61 RGB Studio - Interactive 61-Key RGB Painter, Music Reactive & Animation Widget
Cross-platform PySide6 widget for Royal Kludge RK61 (SinoWealth 258A:00E1).
"""

import json
import os
import math
import time
import threading
from typing import Dict, List, Optional

from PySide6 import QtCore, QtGui
from PySide6.QtCore import Qt, QRectF, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame,
    QComboBox, QSlider, QCheckBox, QColorDialog, QMessageBox, QProgressBar,
    QTabWidget, QFileDialog, QInputDialog
)

from rk61_hid import Rk61RgbController, RK61_KEYS, RK61_MODES
from rk61_animator import (
    compute_rk61_music_frame,
    compute_rk61_screen_frame,
    compute_rk61_sw_frame,
    ScreenAmbientWorker,
)
from rk61_presets import (
    build_mode_export_payload,
    compute_user_animation_frame,
    make_animation_id,
    parse_mode_import_payload,
    sanitize_animation,
    sanitize_mode_state,
)
from rk61_anim_editor import Rk61AnimationMaker
from rk61_interactive import (
    INTERACTIVE_MODES,
    KEY_TYPE_COLORS,
    InteractiveRgbEngine,
    KeyEventWorker,
    classify_key_label,
    is_input_event_readable,
)


class UsageBar(QProgressBar):
    """Clean segmented neon progress bar for audio level display."""

    def __init__(self, color: str = "#00d4ff", height: int = 12, parent=None):
        super().__init__(parent)
        self.setRange(0, 100)
        self.setValue(0)
        self.setTextVisible(False)
        self.setFixedHeight(height)
        self._base_color = color
        self._apply_color(color)

    def _apply_color(self, hex_color: str):
        self.setStyleSheet(
            f"QProgressBar {{ background-color: #121726; border: 1px solid #202942; border-radius: {self.height()//2}px; }}"
            f"QProgressBar::chunk {{ background-color: {hex_color}; border-radius: {self.height()//2}px; }}"
        )

    def set_percent(self, pct: float, auto_warn: bool = True):
        val = max(0, min(100, int(round(pct))))
        self.setValue(val)
        if auto_warn:
            if val >= 85:
                self._apply_color("#ff003c")
            elif val >= 65:
                self._apply_color("#ffb300")
            else:
                self._apply_color(self._base_color)


class Rk61HidStreamWorker(QThread):
    """Non-blocking background HID writer (latest-frame-wins) for high-FPS RK61 RGB streaming."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cond = threading.Condition()
        self._running = True
        self._pending: Optional[List[List[int]]] = None
        self._hidraw_path: Optional[str] = None

    def set_device_path(self, path):
        with self._cond:
            self._hidraw_path = path

    def submit_packets(self, packets: List[List[int]]):
        with self._cond:
            self._pending = packets
            self._cond.notify()

    def stop(self):
        with self._cond:
            self._running = False
            self._cond.notify()
        self.wait(1500)

    def run(self):
        handle = None
        opened_path = None
        try:
            while True:
                with self._cond:
                    while self._running and self._pending is None:
                        self._cond.wait(timeout=0.5)
                    if not self._running:
                        break
                    packets = self._pending
                    self._pending = None
                    path = self._hidraw_path

                if not packets or not path:
                    continue

                if handle is None or opened_path != path:
                    if handle is not None:
                        Rk61RgbController.close_stream_handle(handle)
                        handle = None
                    try:
                        handle = Rk61RgbController.open_stream_handle(path)
                        opened_path = path
                    except Exception:
                        handle = None
                        opened_path = None
                        time.sleep(0.05)
                        continue

                try:
                    Rk61RgbController.write_stream_packets(handle, packets, inter_packet_sleep=0.0015)
                except Exception:
                    Rk61RgbController.close_stream_handle(handle)
                    handle = None
                    opened_path = None
                    time.sleep(0.05)
        finally:
            if handle is not None:
                Rk61RgbController.close_stream_handle(handle)


class Rk61KeyboardPreview(QWidget):
    """Interactive 61-key RK61 ANSI layout preview with live effect & per-key paint support."""

    key_clicked = Signal(int, str)  # (bIndex, key_label)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.mode_bit: int = 1
        self.brightness: int = 5
        self.speed: int = 3
        self.random_colors: bool = False
        self.color: str = "#FF003C"
        self.per_key: Dict[str, str] = {}
        self._phase: float = 0.0
        self._key_rects: List[tuple[int, str, QRectF]] = []

        self.setMinimumHeight(195)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(60)

    def set_state(self, cfg: Dict):
        self.mode_bit = int(cfg.get("mode_bit", 17))
        self.brightness = int(cfg.get("brightness", 5))
        self.speed = int(cfg.get("speed", 3))
        self.random_colors = bool(cfg.get("random_colors", False))
        self.color = cfg.get("color", "#FF003C")
        self.per_key = dict(cfg.get("per_key", {}))
        self.update()

    def _tick(self):
        if self.mode_bit not in (14, 17):
            self._phase = (self._phase + 0.04 * self.speed) % (2.0 * math.pi * 100.0)
            self.update()

    def _key_color(self, b_idx: int, cx_norm: float, cy_norm: float) -> QColor:
        if self.brightness <= 0:
            return QColor("#181d2b")
        scale = 0.35 + 0.65 * (self.brightness / 5.0)

        if self.mode_bit == 14:  # Custom per-key
            hx = self.per_key.get(str(b_idx))
            if not hx or hx.upper() == "#000000":
                return QColor("#141926")
            base = QColor(hx)
        elif self.mode_bit == 17 and not self.random_colors:  # Steady
            base = QColor(self.color)
        elif self.mode_bit == 18:  # Breathing
            t = 0.5 + 0.5 * math.sin(self._phase)
            c = QColor.fromHsv(int((self._phase * 15) % 360), 230, 255) if self.random_colors else QColor(self.color)
            base = QColor(int(c.red() * t), int(c.green() * t), int(c.blue() * t))
        else:
            hue = int((cx_norm * 240.0 + cy_norm * 70.0 - self._phase * 40.0) % 360)
            base = QColor.fromHsv(hue, 235, 255) if (self.random_colors or self.mode_bit != 17) else QColor(self.color)

        return QColor(int(base.red() * scale), int(base.green() * scale), int(base.blue() * scale))

    def mousePressEvent(self, event: QtGui.QMouseEvent):
        pos = event.position()
        for b_idx, lbl, rect in self._key_rects:
            if rect.contains(pos):
                self.key_clicked.emit(b_idx, lbl)
                return

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        h = self.height()

        deck = QRectF(8, 6, w - 16, h - 12)
        painter.setBrush(QColor("#0a0d16"))
        painter.setPen(QPen(QColor("#202942"), 1.5))
        painter.drawRoundedRect(deck, 10, 10)

        # Map RK61 coordinate bounds (6..702 x 7..232) cleanly inside deck
        pad_x, pad_y = 20.0, 16.0
        avail_w = w - 2 * pad_x
        avail_h = h - 2 * pad_y
        sx = avail_w / 708.0
        sy = avail_h / 238.0
        sc = min(sx, sy)
        ox = pad_x + (avail_w - 708.0 * sc) / 2.0
        oy = pad_y + (avail_h - 238.0 * sc) / 2.0

        self._key_rects.clear()
        painter.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))

        for lbl, b_idx, x1, y1, x2, y2 in RK61_KEYS:
            rx = ox + x1 * sc
            ry = oy + y1 * sc
            rw = max(12.0, (x2 - x1) * sc)
            rh = max(12.0, (y2 - y1) * sc)
            rect = QRectF(rx, ry, rw, rh)
            self._key_rects.append((b_idx, lbl, rect))

            col = self._key_color(b_idx, x1 / 708.0, y1 / 238.0)
            fill_col = QColor(col)
            fill_col.setAlpha(60 if self.brightness > 0 else 20)
            painter.setBrush(fill_col)
            painter.setPen(QPen(col, 1.3))
            painter.drawRoundedRect(rect, 4, 4)

            painter.setPen(QColor("#dbe3f4") if self.brightness > 0 else QColor("#5c6782"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, lbl)

        painter.end()


class Rk61RgbPanel(QWidget):
    """Full RK61 (258A:00E1) RGB control tab widget with Music Reactive mode."""

    audio_requested = Signal(bool)

    _BUILTIN_SW_ANIMS = [
        ("off", "Off"),
        ("sw_rk_rog_sleep", "ROG Sleep Double-Blink & Wave (GL553VD)"),
        ("sw_screen_zones", "Screen Ambilight (Per-Key Mirror)"),
        ("sw_screen_ambient", "Screen Ambient Mood (Dominant Color)"),
        ("sw_rk_heartbeat", "Double-Thump Heartbeat Pulse"),
        ("sw_rk_meteors", "Shooting Meteor Shower"),
        ("sw_rk_lightning", "Thunderstorm Lightning Bolts"),
        ("sw_rk_dna_helix", "Floating DNA Double Helix"),
        ("sw_rk_pong", "Retro Pong Arcade Rally"),
        ("sw_rk_snake_chase", "Serpentine Neon Snake"),
        ("sw_rk_spiral", "Hypnotic Galaxy Spiral"),
        ("sw_rk_fireworks", "Skyburst Fireworks Show"),
        ("sw_rk_lava_lamp", "Molten Lava Blobs"),
        ("sw_rk_beacon", "Dual Lighthouse Beacon"),
        ("sw_rk_ripple_drop", "Raindrop Puddle Ripples"),
        ("sw_rk_cyber_glitch", "Cyberpunk Scanline Glitch"),
        ("sw_rk_checker_morph", "Breathing Diamond Checker"),
        ("sw_rk_sunset_waves", "Ocean Sunset Horizon"),
        ("sw_rk_outrun_drive", "Outrun Night Highway"),
        ("sw_rk_miami_breeze", "Miami Vice Palm Breeze"),
        ("sw_rk_vhs_tracking", "Analog VHS Tape Tracking"),
        ("sw_rk_vapor_sun", "Retrowave Striped Sun"),
        ("sw_rk_arcade_carpet", "90s Neon Arcade Carpet"),
        ("sw_rk_synth_grid", "Endless Neon Wireframe Grid"),
        ("sw_rk_flamingo_glow", "Vice Flamingo & Aqua Glow"),
        ("sw_rk_neon_sign", "Vice Diner Neon Sign"),
        ("sw_rk_tokyo_drift", "Midnight Vaporwave Rain"),
        ("sw_rk_laser_prism", "80s Chroma Prism Sweep"),
        ("sw_rk_police_sweep", "Tactical Red/Blue Sweep"),
        ("sw_rk_starfield", "Hyperdrive Warp Starfield"),
        ("sw_rk_aurora_curtain", "Northern Lights Curtains"),
        ("sw_rk_orb_orbit", "Twin Binary Planet Orbit"),
        ("sw_rk_radar", "Tactical Sonar & Target Blips"),
        ("sw_rk_scanner", "ROG Knight Scanner"),
        ("sw_rk_matrix", "Cyber Matrix Rain"),
        ("sw_rk_plasma", "Pastel Aurora Drift"),
        ("sw_rk_fire", "Campfire / ROG Ember"),
        ("sw_rk_thermal", "Live CPU/GPU Thermal Map"),
    ]

    def __init__(self, engine, controller: Optional[Rk61RgbController] = None, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.rk = controller or Rk61RgbController()
        self._state = self._load_state()
        self._brush_color = self._state.get("color", "#FF003C")
        self._music_mode = "off"
        self._sw_anim_mode = "off"
        self._inter_mode = "off"
        self._inter_engine = InteractiveRgbEngine()
        self._latest_hybrid_music: Dict[str, str] = {}
        self._key_worker: Optional[KeyEventWorker] = None
        self._inter_timer = QTimer(self)
        self._inter_timer.timeout.connect(self._on_inter_tick)
        self._music_phase = 0.0
        self._sw_phase = 0.0
        self._user_anim_elapsed = 0.0
        self._last_usb_send = 0.0
        self._latched_beat = 0.0
        self._latched_raw_beat = 0.0
        self._beat_idx = 0
        self._beat_vel = 0.0
        self._prev_raw_beat = 0.0
        self._prev_scaled_rms = 0.0
        self._last_beat_jump_t = 0.0
        self._last_pulse_rgb = (0, 0, 0)
        self._smooth_keys: Dict[str, tuple[float, float, float]] = {}
        self._cpu_temp = 55
        self._gpu_temp = 50
        self._frame_count = 0
        self._was_silent = False
        self._stream_worker: Optional[Rk61HidStreamWorker] = None
        self._screen_worker: Optional[ScreenAmbientWorker] = None
        self._was_rk_writable: Optional[bool] = None
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._save_state)
        self._sw_timer = QTimer(self)
        self._sw_timer.timeout.connect(self._on_sw_anim_tick)

        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(8)

        self.tabs = QTabWidget()
        self.tabs.setStyleSheet(
            "QTabWidget::pane { border: none; }"
            "QTabBar::tab { background-color: #101522; color: #8f9bb8; border: 1px solid #1f273d; "
            "border-bottom: none; border-top-left-radius: 8px; border-top-right-radius: 8px; "
            "padding: 7px 16px; margin-right: 4px; font-weight: bold; font-size: 12px; }"
            "QTabBar::tab:selected { background-color: #161d31; color: #ffffff; border-color: #ff003c; }"
        )
        outer_layout.addWidget(self.tabs)

        studio_page = QWidget()
        layout = QVBoxLayout(studio_page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(10)

        # 1. Visual 61-key RK61 Preview Card
        prev_card = QFrame()
        prev_card.setObjectName("card")
        pl = QVBoxLayout(prev_card)
        pl.setContentsMargins(16, 12, 16, 12)
        pl.setSpacing(8)

        hdr = QHBoxLayout()
        title = QLabel("ROYAL KLUDGE RK61 (60%) • INTERACTIVE PER-KEY RGB")
        title.setStyleSheet("font-weight: bold; font-size: 13px; color: #ff2a55; letter-spacing: 1px;")
        self.device_badge = QLabel("Checking RK61...")
        hdr.addWidget(title)
        hdr.addStretch()
        hdr.addWidget(self.device_badge)
        pl.addLayout(hdr)

        self.preview = Rk61KeyboardPreview()
        self.preview.key_clicked.connect(self._on_key_clicked)
        pl.addWidget(self.preview)

        hint_row = QHBoxLayout()
        hint = QLabel("Tip: Select 'Custom (Per-Key RGB)' and click individual keys above to paint them with the Brush color.")
        hint.setStyleSheet("color: #7d89a3; font-size: 11px;")
        self.udev_btn = QPushButton("Enable Passwordless USB Access (udev)")
        self.udev_btn.setStyleSheet("padding: 4px 10px; font-size: 11px;")
        self.udev_btn.clicked.connect(self._on_install_udev)
        hint_row.addWidget(hint)
        hint_row.addStretch()
        hint_row.addWidget(self.udev_btn)
        pl.addLayout(hint_row)
        layout.addWidget(prev_card)

        # 2. Controls Card
        ctrl_card = QFrame()
        ctrl_card.setObjectName("card")
        cl = QVBoxLayout(ctrl_card)
        cl.setContentsMargins(16, 12, 16, 12)
        cl.setSpacing(10)

        row1 = QHBoxLayout()
        row1.setSpacing(10)
        combo_style = (
            "QComboBox { background-color: #121727; color: #ffffff; border: 1px solid #27324f; "
            "border-radius: 6px; padding: 5px 10px; font-weight: 600; }"
            "QComboBox QAbstractItemView { background-color: #121727; color: #ffffff; selection-background-color: #ff003c; }"
        )

        self.mode_combo = QComboBox()
        self.mode_combo.setStyleSheet(combo_style)
        for m_bit, m_name in RK61_MODES:
            self.mode_combo.addItem(m_name, m_bit)
        self.mode_combo.currentIndexChanged.connect(self._on_ui_changed)

        self.color_btn = QPushButton("Brush / Color")
        self.color_btn.clicked.connect(self._pick_color)

        self.random_chk = QCheckBox("Random / Multi-Color")
        self.random_chk.toggled.connect(self._on_ui_changed)

        row1.addWidget(QLabel("Hardware Mode:"))
        row1.addWidget(self.mode_combo, stretch=1)
        row1.addWidget(self.color_btn)
        row1.addWidget(self.random_chk)
        cl.addLayout(row1)

        # Sliders row: Brightness, Speed, Sleep
        row2 = QHBoxLayout()
        row2.setSpacing(12)

        self.bright_lbl = QLabel("Brightness: 5/5")
        self.bright_slider = QSlider(Qt.Orientation.Horizontal)
        self.bright_slider.setRange(0, 5)
        self.bright_slider.valueChanged.connect(self._on_ui_changed)

        self.speed_lbl = QLabel("Speed: 3/5")
        self.speed_slider = QSlider(Qt.Orientation.Horizontal)
        self.speed_slider.setRange(1, 5)
        self.speed_slider.valueChanged.connect(self._on_ui_changed)

        self.sleep_lbl = QLabel("Sleep: 5")
        self.sleep_slider = QSlider(Qt.Orientation.Horizontal)
        self.sleep_slider.setRange(1, 5)
        self.sleep_slider.valueChanged.connect(self._on_ui_changed)

        row2.addWidget(self.bright_lbl)
        row2.addWidget(self.bright_slider, stretch=1)
        row2.addWidget(self.speed_lbl)
        row2.addWidget(self.speed_slider, stretch=1)
        row2.addWidget(self.sleep_lbl)
        row2.addWidget(self.sleep_slider, stretch=1)
        cl.addLayout(row2)

        # Per-Key tools + Apply
        row3 = QHBoxLayout()
        paint_all_btn = QPushButton("Fill All Keys")
        paint_all_btn.clicked.connect(self._paint_all_keys)
        wasd_btn = QPushButton("Highlight WASD + Gamer")
        wasd_btn.clicked.connect(self._paint_wasd_gamer)
        clear_btn = QPushButton("Clear Keys")
        clear_btn.clicked.connect(self._clear_per_key)
        apply_btn = QPushButton("Apply to RK61")
        apply_btn.setObjectName("rog_red_btn")
        apply_btn.clicked.connect(lambda: self.apply_to_keyboard(silent=False))

        row3.addWidget(paint_all_btn)
        row3.addWidget(wasd_btn)
        row3.addWidget(clear_btn)
        row3.addStretch()
        row3.addWidget(apply_btn)
        cl.addLayout(row3)
        layout.addWidget(ctrl_card)

        # 3. Music Reactive Visualizer Card
        mus_card = QFrame()
        mus_card.setObjectName("card")
        mv = QVBoxLayout(mus_card)
        mv.setContentsMargins(16, 10, 16, 10)
        mv.setSpacing(8)

        ml = QHBoxLayout()
        ml.setSpacing(8)
        m_lbl = QLabel("MUSIC REACTIVE (PIPEWIRE):")
        m_lbl.setStyleSheet("font-weight: bold; font-size: 12px; color: #00e676; letter-spacing: 0.5px;")
        self.music_combo = QComboBox()
        self.music_combo.setStyleSheet(combo_style)
        for mid, mname in [
            ("off", "Off (Hardware Mode)"),
            ("music_stickman", "Dancing Music Stickman"),
            ("music_ball_expand", "Center Expanding Ball (Gain Orb)"),
            ("music_shape_morph", "Trippy Morph (Circle / Triangle / Box)"),
            ("music_shape_circle", "Hollow Expanding Circle"),
            ("music_shape_triangle", "Hollow Spinning Triangle"),
            ("music_shape_rect", "Hollow Expanding Rectangle"),
            ("music_kaleidoscope", "4-Way Audio Kaleidoscope"),
            ("music_radar_sweep", "Hypnotic Polar Radar Sweep"),
            ("music_diamond_echo", "Hollow Diamond Shockwaves"),
            ("music_lissajous", "Lissajous Laser Knot"),
            ("music_aurora", "Smooth Music Aurora Wave"),
            ("music_rainbow_flow", "Sound-Driven Rainbow River"),
            ("music_bass_zones", "3-Zone Kinetic (Bass/Vocal/Treble)"),
            ("music_beat_rings", "Beat Shockwave Rings"),
            ("music_waterfall", "Symmetrical Sound Tide"),
            ("music_helix", "Musical Dual-Helix Wave"),
            ("music_starlight", "Cosmic Velvet Starlight"),
            ("music_vu_split", "Dual Bass vs Treble Clash"),
            ("music_eq", "14-Band Spectrum EQ"),
            ("music_eq_mirror", "Center-Out Mirror EQ"),
            ("music_wave_horz", "5-Row Horizontal VU"),
            ("music_fire", "Audio-Reactive Fire"),
            ("music_sparkle", "Bass + Treble Sparkle"),
            ("music_sunset_horizon", "Ocean Sunset Horizon (Music Reactive)"),
            ("music_outrun_grid", "Outrun Laser Grid (Synthwave)"),
            ("music_vice_palm", "Miami Vice Palm & Skyline"),
            ("music_cassette_eq", "Retro Cassette Tape Reels"),
            ("music_synth_scanlines", "CRT Synthwave Scanlines"),
            ("music_vice_dual_chase", "Vice City Pink vs Cyan Pursuit"),
            ("music_vapor_rain", "Vaporwave Midnight Rain"),
            ("music_arcade_spectrum", "Outrun 5-Tier Arcade Bars"),
            ("music_laser_bounce", "Synthwave Ricochet Lasers"),
            ("music_miami_heartbeat", "Midnight Flamingo Heartbeat"),
            ("music_ripple", "Center Bass Ripple"),
            ("music_pulse", "Smooth Beat Glow"),
            ("music_cyber_shift", "Dual-Tone Beat Crossfade"),
        ]:
            self.music_combo.addItem(mname, mid)
        self.music_combo.currentIndexChanged.connect(self._on_music_mode_changed)

        self.palette_combo = QComboBox()
        self.palette_combo.setStyleSheet(combo_style)
        for pid, pname in [
            ("rog", "Palette: ROG Crimson/Cyan"),
            ("freq_live", "Palette: Live Freq (Bass=Red, Mid=Grn, High=Cyan)"),
            ("freq_fire_ice", "Palette: Bass Red / Mid Gold / Treble Ice"),
            ("freq_synth", "Palette: Bass Violet / Mid Mint / Treble Blue"),
            ("spectrum", "Palette: Full Spectrum"),
            ("cyber", "Palette: Cyberpunk Neon"),
            ("vaporwave", "Palette: Vaporwave Pink/Teal"),
            ("lava_inferno", "Palette: Molten Lava"),
            ("sunset", "Palette: Sunset Ember"),
            ("emerald", "Palette: Emerald Ocean"),
            ("pastel", "Palette: Pastel Aurora"),
            ("mono", "Palette: Primary Brush"),
        ]:
            self.palette_combo.addItem(pname, pid)
        self.palette_combo.currentIndexChanged.connect(lambda: self._schedule_save())

        self.sens_lbl = QLabel("Gain: 1.0x")
        self.sens_slider = QSlider(Qt.Orientation.Horizontal)
        self.sens_slider.setRange(2, 30)
        self.sens_slider.setValue(10)
        self.sens_slider.valueChanged.connect(lambda v: (self.sens_lbl.setText(f"Gain: {v/10.0:.1f}x"), self._schedule_save()))

        self.pace_lbl = QLabel("Flow: Smooth (6)")
        self.pace_slider = QSlider(Qt.Orientation.Horizontal)
        self.pace_slider.setRange(1, 10)
        self.pace_slider.setValue(6)
        self.pace_slider.valueChanged.connect(
            lambda v: (self.pace_lbl.setText(f"Flow: {'Calm' if v <= 3 else ('Smooth' if v <= 7 else 'Snappy')} ({v})"), self._schedule_save())
        )

        self.music_status_lbl = QLabel("Idle")
        self.music_status_lbl.setStyleSheet("color: #8f9bb8; font-size: 11px;")

        self.audio_meter = UsageBar("#00e676", height=10)
        self.audio_meter.setFixedWidth(80)

        ml.addWidget(m_lbl)
        ml.addWidget(self.music_combo, stretch=1)
        ml.addWidget(self.palette_combo)
        ml.addWidget(self.sens_lbl)
        ml.addWidget(self.sens_slider, stretch=1)
        ml.addWidget(self.pace_lbl)
        ml.addWidget(self.pace_slider, stretch=1)
        ml.addWidget(self.audio_meter)
        ml.addWidget(self.music_status_lbl)
        mv.addLayout(ml)

        # Custom 61-key Software Animations row
        sw_l = QHBoxLayout()
        sw_l.setSpacing(8)
        sw_lbl = QLabel("CUSTOM 61-KEY ANIMATIONS:")
        sw_lbl.setStyleSheet("font-weight: bold; font-size: 12px; color: #00c3ff; letter-spacing: 0.5px;")
        self.sw_anim_combo = QComboBox()
        self.sw_anim_combo.setStyleSheet(combo_style)
        self._rebuild_sw_anim_combo()
        self.sw_anim_combo.currentIndexChanged.connect(self._on_sw_anim_changed)

        self.sw_speed_lbl = QLabel("Anim Speed: 80%")
        self.sw_speed_slider = QSlider(Qt.Orientation.Horizontal)
        self.sw_speed_slider.setRange(0, 200)
        self.sw_speed_slider.setValue(80)
        self.sw_speed_slider.valueChanged.connect(lambda v: (self.sw_speed_lbl.setText(f"Anim Speed: {v}%"), self._schedule_save()))

        self.snapshot_btn = QPushButton("Snapshot Frame to RK61")
        self.snapshot_btn.setToolTip("Freeze the current animation frame and save it into RK61 onboard memory")
        self.snapshot_btn.setStyleSheet(
            "QPushButton { background-color: #13223b; color: #00d4ff; border: 1px solid #00aacc; "
            "border-radius: 6px; padding: 5px 10px; font-weight: bold; font-size: 11px; } "
            "QPushButton:hover { background-color: #1a3154; }"
        )
        self.snapshot_btn.clicked.connect(lambda: self._on_snapshot_frame(silent=False))

        maker_btn = QPushButton("Animation Maker")
        maker_btn.setToolTip("Create, edit, preview, and export custom keyframe animations")
        maker_btn.setStyleSheet(
            "QPushButton { background-color: #261327; color: #ff5ca8; border: 1px solid #d500f9; "
            "border-radius: 6px; padding: 5px 10px; font-weight: bold; font-size: 11px; } "
            "QPushButton:hover { background-color: #381a3a; }"
        )
        maker_btn.clicked.connect(lambda: self.tabs.setCurrentIndex(1))

        sw_l.addWidget(sw_lbl)
        sw_l.addWidget(self.sw_anim_combo, stretch=1)
        sw_l.addWidget(self.sw_speed_lbl)
        sw_l.addWidget(self.sw_speed_slider, stretch=1)
        sw_l.addWidget(self.snapshot_btn)
        sw_l.addWidget(maker_btn)
        mv.addLayout(sw_l)

        # Interactive (Key-Type & Typing Reactive) row
        inter_l = QHBoxLayout()
        inter_l.setSpacing(8)
        inter_lbl = QLabel("INTERACTIVE (KEY-TYPE / TYPING):")
        inter_lbl.setStyleSheet("font-weight: bold; font-size: 12px; color: #ff6bd6; letter-spacing: 0.5px;")
        self.inter_combo = QComboBox()
        self.inter_combo.setStyleSheet(combo_style)
        for iid, iname in INTERACTIVE_MODES:
            self.inter_combo.addItem(iname, iid)
        self.inter_combo.currentIndexChanged.connect(self._on_inter_mode_changed)

        self.inter_udev_btn = QPushButton("Enable Key Input")
        self.inter_udev_btn.setToolTip(
            "Install Linux udev rule 66-rk61-input.rules so global RK61 key presses trigger typing RGB without sudo"
        )
        self.inter_udev_btn.setStyleSheet(
            "QPushButton { background-color: #261327; color: #ff6bd6; border: 1px solid #d500f9; "
            "border-radius: 6px; padding: 4px 10px; font-weight: bold; font-size: 11px; } "
            "QPushButton:hover { background-color: #381a3a; }"
        )
        self.inter_udev_btn.clicked.connect(self._on_install_input_udev)
        self.inter_udev_btn.setVisible(False)

        self.inter_reset_btn = QPushButton("Reset")
        self.inter_reset_btn.setToolTip("Reset Whack-a-Key score or restart Pomodoro 25m focus timer")
        self.inter_reset_btn.setStyleSheet("padding: 4px 10px; font-size: 11px; font-weight: bold;")
        self.inter_reset_btn.clicked.connect(self._on_inter_reset_clicked)
        self.inter_reset_btn.setVisible(False)

        self.inter_status_lbl = QLabel("Idle")
        self.inter_status_lbl.setStyleSheet("color: #8f9bb8; font-size: 11px;")

        inter_l.addWidget(inter_lbl)
        inter_l.addWidget(self.inter_combo, stretch=1)
        inter_l.addWidget(self.inter_reset_btn)
        inter_l.addWidget(self.inter_udev_btn)
        inter_l.addWidget(self.inter_status_lbl)
        mv.addLayout(inter_l)
        layout.addWidget(mus_card)

        # 4. Quick Presets, Saved Color Modes & Export/Import Card
        pre_card = QFrame()
        pre_card.setObjectName("card")
        prl = QVBoxLayout(pre_card)
        prl.setContentsMargins(16, 10, 16, 10)
        prl.setSpacing(8)

        ph_row = QHBoxLayout()
        ph = QLabel("COLOR MODES • PRESETS & EXPORT / IMPORT")
        ph.setStyleSheet("font-weight: bold; font-size: 12px; color: #00d4ff; letter-spacing: 1px;")
        save_mode_btn = QPushButton("Save Current Mode...")
        save_mode_btn.clicked.connect(self._on_save_user_mode)
        export_mode_btn = QPushButton("Export Mode...")
        export_mode_btn.clicked.connect(self._on_export_mode)
        import_mode_btn = QPushButton("Import Mode...")
        import_mode_btn.clicked.connect(self._on_import_mode)
        for b in (save_mode_btn, export_mode_btn, import_mode_btn):
            b.setStyleSheet("padding: 4px 10px; font-size: 11px;")

        ph_row.addWidget(ph)
        ph_row.addStretch()
        ph_row.addWidget(save_mode_btn)
        ph_row.addWidget(export_mode_btn)
        ph_row.addWidget(import_mode_btn)
        prl.addLayout(ph_row)

        pr_row = QHBoxLayout()
        presets = [
            ("ROG Crimson", {"mode_bit": 17, "color": "#FF003C", "random_colors": False, "brightness": 5}),
            ("Cyber Cyan", {"mode_bit": 17, "color": "#00D4FF", "random_colors": False, "brightness": 5}),
            ("Neon Stream", {"mode_bit": 1, "speed": 3, "brightness": 5, "random_colors": True}),
            ("Sine Wave", {"mode_bit": 4, "speed": 3, "brightness": 5, "random_colors": True}),
            ("Ripples", {"mode_bit": 2, "color": "#FF003C", "random_colors": True, "brightness": 5}),
            ("Stars Twinkle", {"mode_bit": 6, "random_colors": True, "brightness": 5}),
            ("Stealth Off", {"brightness": 0}),
        ]
        for lbl, pcfg in presets:
            pb = QPushButton(lbl)
            pb.setStyleSheet("padding: 6px 10px; font-size: 11px;")
            pb.clicked.connect(lambda checked=False, c=pcfg: self._apply_preset(c))
            pr_row.addWidget(pb)
        prl.addLayout(pr_row)

        saved_row = QHBoxLayout()
        saved_row.setSpacing(8)
        saved_lbl = QLabel("Saved Modes:")
        saved_lbl.setStyleSheet("color: #8f9bb8; font-size: 11px; font-weight: bold;")
        self.saved_modes_combo = QComboBox()
        self.saved_modes_combo.setStyleSheet(combo_style)
        load_saved_btn = QPushButton("Load Mode")
        load_saved_btn.setStyleSheet("padding: 5px 10px; font-size: 11px;")
        load_saved_btn.clicked.connect(self._on_load_user_mode)
        del_saved_btn = QPushButton("Delete")
        del_saved_btn.setStyleSheet("padding: 5px 10px; font-size: 11px;")
        del_saved_btn.clicked.connect(self._on_delete_user_mode)
        saved_row.addWidget(saved_lbl)
        saved_row.addWidget(self.saved_modes_combo, stretch=1)
        saved_row.addWidget(load_saved_btn)
        saved_row.addWidget(del_saved_btn)
        prl.addLayout(saved_row)

        layout.addWidget(pre_card)
        layout.addStretch()

        self.anim_maker = Rk61AnimationMaker(
            get_animations_cb=self._get_user_animations,
            save_animations_cb=self._set_user_animations,
        )
        self.anim_maker.animations_changed.connect(self._on_user_animations_changed)
        self.anim_maker.use_animation_requested.connect(self._on_use_maker_animation)
        self.anim_maker.live_preview_frame.connect(self._on_maker_live_frame)

        self.tabs.addTab(studio_page, "RGB Studio & Presets")
        self.tabs.addTab(self.anim_maker, "Animation Maker")
        self.tabs.currentChanged.connect(self._on_tab_changed)

        self._refresh_saved_modes_combo()

        self.refresh_device_status()
        init_info = self.rk.get_device_info()
        self._was_rk_writable = bool(init_info["available"] and init_info["writable"])
        self._sync_ui()
        self._restore_live_ui_controls()
        QTimer.singleShot(250, self._restore_saved_live_mode)

    def _load_state(self) -> Dict:
        saved = self.engine.config.get("rk61_rgb", {})
        return {
            "mode_bit": int(saved.get("mode_bit", 1)),
            "color": saved.get("color", "#FF003C"),
            "random_colors": bool(saved.get("random_colors", False)),
            "brightness": int(saved.get("brightness", 5)),
            "speed": int(saved.get("speed", 3)),
            "sleep": int(saved.get("sleep", 5)),
            "per_key": dict(saved.get("per_key", {})),
            "music_mode": str(saved.get("music_mode", "off")),
            "sw_anim_mode": str(saved.get("sw_anim_mode", "off")),
            "inter_mode": str(saved.get("inter_mode", "off")),
            "palette": str(saved.get("palette", "rog")),
            "gain": int(saved.get("gain", 10)),
            "flow": int(saved.get("flow", 6)),
            "sw_speed": int(saved.get("sw_speed", 80)),
        }

    def _schedule_save(self):
        self._save_timer.start(250)

    def _save_state(self):
        self._state["music_mode"] = self._music_mode
        self._state["sw_anim_mode"] = self._sw_anim_mode
        self._state["inter_mode"] = self._inter_mode
        self._state["palette"] = str(self.palette_combo.currentData() or "rog")
        self._state["gain"] = self.sens_slider.value()
        self._state["flow"] = self.pace_slider.value()
        self._state["sw_speed"] = self.sw_speed_slider.value()
        self.engine.config["rk61_rgb"] = dict(self._state)
        self.engine.save_config()

    def _restore_live_ui_controls(self):
        st = self._state
        for w in (self.palette_combo, self.sens_slider, self.pace_slider, self.sw_speed_slider):
            w.blockSignals(True)
        pidx = max(0, self.palette_combo.findData(st.get("palette", "rog")))
        self.palette_combo.setCurrentIndex(pidx)
        self.sens_slider.setValue(max(2, min(30, int(st.get("gain", 10)))))
        self.pace_slider.setValue(max(1, min(10, int(st.get("flow", 6)))))
        self.sw_speed_slider.setValue(max(0, min(200, int(st.get("sw_speed", 80)))))
        for w in (self.palette_combo, self.sens_slider, self.pace_slider, self.sw_speed_slider):
            w.blockSignals(False)

        gv = self.sens_slider.value()
        pv = self.pace_slider.value()
        sv = self.sw_speed_slider.value()
        self.sens_lbl.setText(f"Gain: {gv/10.0:.1f}x")
        self.pace_lbl.setText(f"Flow: {'Calm' if pv <= 3 else ('Smooth' if pv <= 7 else 'Snappy')} ({pv})")
        self.sw_speed_lbl.setText(f"Anim Speed: {sv}%")

    def _restore_saved_live_mode(self):
        saved_music = self._state.get("music_mode", "off")
        saved_sw = self._state.get("sw_anim_mode", "off")
        saved_inter = self._state.get("inter_mode", "off")
        if saved_music != "off":
            idx = self.music_combo.findData(saved_music)
            if idx > 0:
                self.music_combo.setCurrentIndex(idx)
                return
        if saved_sw != "off":
            idx = self.sw_anim_combo.findData(saved_sw)
            if idx > 0:
                self.sw_anim_combo.setCurrentIndex(idx)
                return
        if saved_inter != "off":
            idx = self.inter_combo.findData(saved_inter)
            if idx > 0:
                self.inter_combo.setCurrentIndex(idx)
                return
        info = self.rk.get_device_info()
        if info["available"] and info["writable"]:
            self.apply_to_keyboard(silent=True)

    def _reapply_current_on_plug(self):
        self.refresh_device_status()
        info = self.rk.get_device_info()
        if not (info["available"] and info["writable"]):
            return
        if self._music_mode != "off":
            self._was_silent = False
            self._ensure_stream_worker(info["device_path_obj"])
            self.music_status_lbl.setText("● Live Music Active (0x06 RAM)")
            self.music_status_lbl.setStyleSheet("color: #00d26a; font-size: 11px; font-weight: bold;")
            self.audio_requested.emit(True)
        elif self._sw_anim_mode != "off":
            self._ensure_stream_worker(info["device_path_obj"])
            if self._sw_anim_mode not in ("sw_screen_zones", "sw_screen_ambient"):
                self._on_sw_anim_tick()
        elif self._inter_mode != "off":
            self._ensure_stream_worker(info["device_path_obj"])
            if self._inter_mode == "inter_music_typing_hybrid":
                self.audio_requested.emit(True)
            self._start_key_worker()
            self._inter_timer.start(75)
            self._on_inter_tick()
        else:
            self.apply_to_keyboard(silent=True)

    def refresh_device_status(self):
        info = self.rk.get_device_info()
        if not info["available"]:
            self.device_badge.setText("○ RK61 USB HID Not Detected")
            col = "#ffaa00"
            self.udev_btn.setVisible(False)
        elif info["writable"]:
            self.device_badge.setText(f"● {info['device_name']} ({info['hidraw_path']} • Direct)")
            col = "#00e676"
            self.udev_btn.setVisible(False)
        else:
            self.device_badge.setText(f"● {info['device_name']} ({info['hidraw_path']} • Needs udev/admin)")
            col = "#00c3ff"
            self.udev_btn.setVisible(True)
        self.device_badge.setStyleSheet(
            f"background-color: #0e1422; color: {col}; border: 1px solid #222c45; "
            "padding: 4px 10px; border-radius: 8px; font-weight: bold; font-size: 11px;"
        )

    def _sync_ui(self):
        st = self._state
        for w in (self.mode_combo, self.random_chk, self.bright_slider, self.speed_slider, self.sleep_slider):
            w.blockSignals(True)
        idx = max(0, self.mode_combo.findData(st["mode_bit"]))
        self.mode_combo.setCurrentIndex(idx)
        self.random_chk.setChecked(st["random_colors"])
        self.bright_slider.setValue(st["brightness"])
        self.speed_slider.setValue(st["speed"])
        self.sleep_slider.setValue(st["sleep"])
        for w in (self.mode_combo, self.random_chk, self.bright_slider, self.speed_slider, self.sleep_slider):
            w.blockSignals(False)

        self.bright_lbl.setText(f"Brightness: {st['brightness']}/5")
        self.speed_lbl.setText(f"Speed: {st['speed']}/5")
        self.sleep_lbl.setText(f"Sleep: {st['sleep']}")

        c = QColor(self._brush_color)
        lum = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
        fg = "#090b10" if lum > 145 else "#ffffff"
        self.color_btn.setText(f"Color: {self._brush_color.upper()}")
        self.color_btn.setStyleSheet(
            f"background-color: {self._brush_color}; color: {fg}; border: 1px solid #ffffff; "
            "border-radius: 6px; padding: 6px 10px; font-weight: bold; font-size: 12px;"
        )
        self.preview.set_state(st)

    def _on_ui_changed(self):
        self._state["mode_bit"] = int(self.mode_combo.currentData())
        self._state["random_colors"] = self.random_chk.isChecked()
        self._state["brightness"] = self.bright_slider.value()
        self._state["speed"] = self.speed_slider.value()
        self._state["sleep"] = self.sleep_slider.value()
        self._sync_ui()
        self._schedule_save()

    def _pick_color(self):
        chosen = QColorDialog.getColor(QColor(self._brush_color), self, "Select RK61 RGB Color")
        if chosen.isValid():
            self._brush_color = chosen.name().upper()
            self._state["color"] = self._brush_color
            self._state["random_colors"] = False
            self._sync_ui()
            self._schedule_save()

    def _on_key_clicked(self, b_idx: int, _label: str):
        if self._inter_mode != "off":
            kt = classify_key_label(_label)
            self._inter_engine.register_key_event(b_idx, _label, kt, True)
            QTimer.singleShot(140, lambda b=b_idx, l=_label, k=kt: self._inter_engine.register_key_event(b, l, k, False))
            self._on_inter_tick()
            return
        self._state["mode_bit"] = 14
        key = str(b_idx)
        if self._state["per_key"].get(key) == self._brush_color:
            del self._state["per_key"][key]
        else:
            self._state["per_key"][key] = self._brush_color
        self._sync_ui()

    def _paint_all_keys(self):
        self._state["mode_bit"] = 14
        for _, b_idx, *_ in RK61_KEYS:
            self._state["per_key"][str(b_idx)] = self._brush_color
        self._sync_ui()

    def _paint_wasd_gamer(self):
        self._state["mode_bit"] = 14
        self._state["per_key"] = {}
        wasd_labels = {"W", "A", "S", "D"}
        mod_labels = {"Esc", "Shift", "Ctrl", "Space", "Enter"}
        for lbl, b_idx, *_ in RK61_KEYS:
            if lbl in wasd_labels:
                self._state["per_key"][str(b_idx)] = "#FF003C"
            elif lbl in mod_labels:
                self._state["per_key"][str(b_idx)] = "#00D4FF"
            else:
                self._state["per_key"][str(b_idx)] = "#1B2236"
        self._sync_ui()

    def _clear_per_key(self):
        self._state["mode_bit"] = 14
        self._state["per_key"] = {}
        self._sync_ui()

    def _apply_preset(self, preset: Dict):
        if self._music_mode != "off":
            self.music_combo.setCurrentIndex(0)
        if self._sw_anim_mode != "off":
            self.sw_anim_combo.setCurrentIndex(0)
        if self._inter_mode != "off":
            self.inter_combo.setCurrentIndex(0)
        for k, v in preset.items():
            self._state[k] = v
        if "color" in preset:
            self._brush_color = preset["color"]
        self._sync_ui()
        self.apply_to_keyboard(silent=True)

    # ── User Animations & Color Mode Export / Import ──────────────────
    def _get_user_animations(self) -> List[Dict]:
        raw = self.engine.config.get("rk61_user_animations", [])
        if not isinstance(raw, list):
            return []
        return [sanitize_animation(a) for a in raw if isinstance(a, dict)]

    def _set_user_animations(self, anims: List[Dict]):
        self.engine.config["rk61_user_animations"] = [sanitize_animation(a) for a in anims]
        self.engine.save_config()

    def _find_user_animation(self, anim_id: str) -> Optional[Dict]:
        for anim in self._get_user_animations():
            if anim["id"] == anim_id:
                return anim
        return None

    def _rebuild_sw_anim_combo(self):
        cur = self.sw_anim_combo.currentData() if self.sw_anim_combo.count() else "off"
        self.sw_anim_combo.blockSignals(True)
        self.sw_anim_combo.clear()
        for sid, sname in self._BUILTIN_SW_ANIMS:
            self.sw_anim_combo.addItem(sname, sid)
        for anim in self._get_user_animations():
            self.sw_anim_combo.addItem(f"★ {anim['name']} (Maker)", f"user:{anim['id']}")
        idx = self.sw_anim_combo.findData(cur)
        self.sw_anim_combo.setCurrentIndex(max(0, idx))
        self.sw_anim_combo.blockSignals(False)

    def _on_user_animations_changed(self):
        prev_mode = self._sw_anim_mode
        self._rebuild_sw_anim_combo()
        if prev_mode.startswith("user:") and self.sw_anim_combo.findData(prev_mode) < 0:
            self.sw_anim_combo.setCurrentIndex(0)

    def _on_use_maker_animation(self, sw_id: str):
        self._rebuild_sw_anim_combo()
        idx = self.sw_anim_combo.findData(sw_id)
        if idx >= 0:
            self.tabs.setCurrentIndex(0)
            self.sw_anim_combo.setCurrentIndex(idx)

    def _on_tab_changed(self, idx: int):
        if idx == 0 and hasattr(self, "anim_maker"):
            self.anim_maker.stop_preview()

    def _on_maker_live_frame(self, per_key: Dict[str, str]):
        if self._music_mode != "off":
            self.music_combo.setCurrentIndex(0)
        if self._sw_anim_mode != "off":
            self.sw_anim_combo.setCurrentIndex(0)
        info = self.rk.get_device_info()
        if info["available"] and info["writable"]:
            self._ensure_stream_worker(info["device_path_obj"])
            bright = max(1, self._state.get("brightness", 5))
            bufs = self.rk.build_live_frame_buffers(per_key, brightness=bright)
            self._stream_worker.submit_packets(bufs)

    def _get_saved_modes(self) -> List[Dict]:
        raw = self.engine.config.get("rk61_saved_modes", [])
        return [m for m in raw if isinstance(m, dict) and isinstance(m.get("mode"), dict)] if isinstance(raw, list) else []

    def _refresh_saved_modes_combo(self):
        self.saved_modes_combo.clear()
        modes = self._get_saved_modes()
        if not modes:
            self.saved_modes_combo.addItem("(No saved custom modes yet)", None)
            return
        for i, entry in enumerate(modes):
            self.saved_modes_combo.addItem(str(entry.get("name") or f"Mode {i + 1}"), i)

    def _capture_full_mode_state(self) -> Dict:
        self._state["music_mode"] = self._music_mode
        self._state["sw_anim_mode"] = self._sw_anim_mode
        self._state["inter_mode"] = self._inter_mode
        self._state["palette"] = str(self.palette_combo.currentData() or "rog")
        self._state["gain"] = self.sens_slider.value()
        self._state["flow"] = self.pace_slider.value()
        self._state["sw_speed"] = self.sw_speed_slider.value()
        return sanitize_mode_state(self._state)

    def _apply_full_mode_state(self, mode_cfg: Dict):
        clean = sanitize_mode_state(mode_cfg)
        self.stop_stream()
        if self._music_mode != "off":
            self.audio_requested.emit(False)
            self.audio_meter.set_percent(0, auto_warn=False)
            self.music_status_lbl.setText("Idle")
            self.music_status_lbl.setStyleSheet("color: #8f9bb8; font-size: 11px;")

        for w in (self.music_combo, self.sw_anim_combo):
            w.blockSignals(True)
        self.music_combo.setCurrentIndex(0)
        self.sw_anim_combo.setCurrentIndex(0)
        for w in (self.music_combo, self.sw_anim_combo):
            w.blockSignals(False)
        self._music_mode = "off"
        self._sw_anim_mode = "off"

        self._state = dict(clean)
        self._brush_color = clean["color"]
        self._sync_ui()
        self._restore_live_ui_controls()
        self._save_state()

        if clean["music_mode"] != "off":
            idx = self.music_combo.findData(clean["music_mode"])
            if idx > 0:
                self.music_combo.setCurrentIndex(idx)
                return
        if clean["sw_anim_mode"] != "off":
            idx = self.sw_anim_combo.findData(clean["sw_anim_mode"])
            if idx > 0:
                self.sw_anim_combo.setCurrentIndex(idx)
                return
        self.apply_to_keyboard(silent=True)

    def _on_save_user_mode(self):
        name, ok = QInputDialog.getText(self, "Save Color Mode", "Preset name:")
        if not ok or not name.strip():
            return
        mode_name = name.strip()[:60]
        saved = self._get_saved_modes()
        entry = {"name": mode_name, "mode": self._capture_full_mode_state()}
        existing_idx = next((i for i, m in enumerate(saved) if m.get("name") == mode_name), None)
        if existing_idx is not None:
            saved[existing_idx] = entry
        else:
            saved.append(entry)
        self.engine.config["rk61_saved_modes"] = saved
        self.engine.save_config()
        self._refresh_saved_modes_combo()
        idx = self.saved_modes_combo.findText(mode_name)
        if idx >= 0:
            self.saved_modes_combo.setCurrentIndex(idx)

    def _on_load_user_mode(self):
        idx = self.saved_modes_combo.currentData()
        if idx is None:
            return
        saved = self._get_saved_modes()
        if 0 <= int(idx) < len(saved):
            self._apply_full_mode_state(saved[int(idx)]["mode"])

    def _on_delete_user_mode(self):
        idx = self.saved_modes_combo.currentData()
        if idx is None:
            return
        saved = self._get_saved_modes()
        if 0 <= int(idx) < len(saved):
            saved.pop(int(idx))
            self.engine.config["rk61_saved_modes"] = saved
            self.engine.save_config()
            self._refresh_saved_modes_combo()

    def _on_export_mode(self):
        mode_state = self._capture_full_mode_state()
        custom_anim = None
        if mode_state["sw_anim_mode"].startswith("user:"):
            custom_anim = self._find_user_animation(mode_state["sw_anim_mode"].split(":", 1)[1])

        default_name = (
            custom_anim["name"] if custom_anim
            else (self.saved_modes_combo.currentText() if self.saved_modes_combo.currentData() is not None else "rk61_color_mode")
        )
        slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in default_name).strip("_") or "rk61_color_mode"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export RK61 Color Mode",
            f"{slug}.rk61mode.json",
            "RK61 Color Mode (*.rk61mode.json *.json)",
        )
        if not path:
            return
        try:
            payload = build_mode_export_payload(default_name, mode_state, custom_animation=custom_anim)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            QMessageBox.information(self, "Mode Exported", f"Exported color mode to:\n{path}")
        except Exception as e:
            QMessageBox.warning(self, "Export Failed", str(e))

    def _on_import_mode(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import RK61 Color Mode",
            "",
            "RK61 Color Mode (*.rk61mode.json *.json)",
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            name, mode_state, bundled_anim = parse_mode_import_payload(data)

            if bundled_anim is not None:
                anims = self._get_user_animations()
                existing = next((a for a in anims if a["id"] == bundled_anim["id"]), None)
                if existing is None:
                    anims.append(bundled_anim)
                elif existing["name"] != bundled_anim["name"]:
                    bundled_anim["id"] = make_animation_id()
                    anims.append(bundled_anim)
                else:
                    anims = [bundled_anim if a["id"] == bundled_anim["id"] else a for a in anims]
                self._set_user_animations(anims)
                mode_state["sw_anim_mode"] = f"user:{bundled_anim['id']}"
                self._rebuild_sw_anim_combo()
                self.anim_maker.reload_from_store()

            # Save into Saved Modes list as well so it stays one click away
            saved = self._get_saved_modes()
            entry = {"name": name, "mode": mode_state}
            existing_idx = next((i for i, m in enumerate(saved) if m.get("name") == name), None)
            if existing_idx is not None:
                saved[existing_idx] = entry
            else:
                saved.append(entry)
            self.engine.config["rk61_saved_modes"] = saved
            self.engine.save_config()
            self._refresh_saved_modes_combo()
            idx = self.saved_modes_combo.findText(name)
            if idx >= 0:
                self.saved_modes_combo.setCurrentIndex(idx)

            self._apply_full_mode_state(mode_state)
            QMessageBox.information(self, "Mode Imported", f"Imported and applied '{name}'.")
        except Exception as e:
            QMessageBox.warning(self, "Import Failed", str(e))

    def _on_install_udev(self):
        ok, msg = self.rk.install_udev_rule()
        self.refresh_device_status()
        if ok:
            QMessageBox.information(self, "RK61 udev Access Enabled", msg)
        else:
            QMessageBox.warning(self, "udev Setup Failed", msg)

    def stop_stream(self):
        self._sw_timer.stop()
        self._inter_timer.stop()
        self._stop_key_worker()
        if hasattr(self, "anim_maker"):
            self.anim_maker.stop_preview()
        if self._screen_worker is not None:
            self._screen_worker.stop()
            self._screen_worker = None
        if self._stream_worker is not None:
            self._stream_worker.stop()
            self._stream_worker = None

    def _stop_key_worker(self):
        if self._key_worker is not None:
            self._key_worker.stop()
            self._key_worker = None

    def _reset_inter_mode_silent(self):
        was_hybrid = self._inter_mode == "inter_music_typing_hybrid"
        self._inter_mode = "off"
        self._inter_timer.stop()
        self._stop_key_worker()
        if was_hybrid and self._music_mode == "off":
            self.audio_requested.emit(False)
            self.audio_meter.set_percent(0, auto_warn=False)
        self._latest_hybrid_music = {}
        if hasattr(self, "inter_combo"):
            self.inter_combo.blockSignals(True)
            self.inter_combo.setCurrentIndex(0)
            self.inter_combo.blockSignals(False)
        if hasattr(self, "inter_reset_btn"):
            self.inter_reset_btn.setVisible(False)
        if hasattr(self, "inter_udev_btn"):
            self.inter_udev_btn.setVisible(False)
        if hasattr(self, "inter_status_lbl"):
            self.inter_status_lbl.setText("Idle")
            self.inter_status_lbl.setStyleSheet("color: #8f9bb8; font-size: 11px;")

    def _on_inter_reset_clicked(self):
        if self._inter_mode == "inter_whack_a_key":
            self._inter_engine.reset_game()
        elif self._inter_mode == "inter_pomodoro_timer":
            self._inter_engine.reset_pomodoro()
        elif self._inter_mode == "inter_combo_meter":
            self._inter_engine.combo_count = 0
        self._on_inter_tick()

    def _on_install_input_udev(self):
        ok, msg = self.rk.install_input_udev_rule()
        if ok:
            QMessageBox.information(self, "Interactive Key Input Enabled", msg)
            if self._inter_mode != "off":
                self._start_key_worker()
        else:
            QMessageBox.warning(self, "Input udev Setup Failed", msg)

    def _start_key_worker(self):
        self._stop_key_worker()
        info = self.rk.get_device_info()
        vid = info.get("vid", "258a")
        pid = info.get("pid", "00e1")
        readable, detail = is_input_event_readable(vid, pid)
        if not readable:
            self.inter_udev_btn.setVisible(True)
            self.inter_status_lbl.setText("Click keys on preview (Enable Key Input for global)")
            self.inter_status_lbl.setStyleSheet("color: #ffaa00; font-size: 11px; font-weight: bold;")
            return
        self.inter_udev_btn.setVisible(False)
        self._key_worker = KeyEventWorker(vid=vid, pid=pid, parent=self)
        self._key_worker.key_event.connect(self._on_global_key_event)
        self._key_worker.status_ready.connect(
            lambda _s: (
                self.inter_status_lbl.setText("● Live Keys Active"),
                self.inter_status_lbl.setStyleSheet("color: #00d26a; font-size: 11px; font-weight: bold;"),
            )
        )
        self._key_worker.error_signal.connect(self._on_key_worker_error)
        self._key_worker.start()

    def _on_key_worker_error(self, msg: str):
        self.inter_udev_btn.setVisible(True)
        self.inter_status_lbl.setText(f"Input: {msg[:34]}")
        self.inter_status_lbl.setStyleSheet("color: #ffaa00; font-size: 11px; font-weight: bold;")

    def _on_global_key_event(self, b_idx: int, label: str, key_type: str, is_press: bool):
        self._inter_engine.register_key_event(b_idx, label, key_type, is_press)

    def _on_inter_mode_changed(self):
        prev_mode = self._inter_mode
        mode = str(self.inter_combo.currentData() or "off")
        self._inter_mode = mode
        if mode == "off":
            self._inter_timer.stop()
            self._stop_key_worker()
            self._inter_engine.reset()
            self._latest_hybrid_music = {}
            self.inter_reset_btn.setVisible(False)
            self.inter_udev_btn.setVisible(False)
            self.inter_status_lbl.setText("Idle")
            self.inter_status_lbl.setStyleSheet("color: #8f9bb8; font-size: 11px;")
            if prev_mode == "inter_music_typing_hybrid" and self._music_mode == "off":
                self.audio_requested.emit(False)
                self.audio_meter.set_percent(0, auto_warn=False)
            self._save_state()
            if self._music_mode == "off" and self._sw_anim_mode == "off":
                self.stop_stream()
                self.apply_to_keyboard(silent=True)
            return

        if self._music_mode != "off":
            self.music_combo.blockSignals(True)
            self.music_combo.setCurrentIndex(0)
            self.music_combo.blockSignals(False)
            self._music_mode = "off"
            if mode != "inter_music_typing_hybrid":
                self.audio_requested.emit(False)
                self.audio_meter.set_percent(0, auto_warn=False)
            self.music_status_lbl.setText("Interactive Active")
        if self._sw_anim_mode != "off":
            self.sw_anim_combo.blockSignals(True)
            self.sw_anim_combo.setCurrentIndex(0)
            self.sw_anim_combo.blockSignals(False)
            self._sw_anim_mode = "off"
            self._sw_timer.stop()
            self._stop_screen_worker()

        self._inter_engine.reset()
        if mode == "inter_whack_a_key":
            self._inter_engine.reset_game()
        elif mode == "inter_pomodoro_timer":
            self._inter_engine.reset_pomodoro()
        self.inter_reset_btn.setVisible(mode in ("inter_whack_a_key", "inter_pomodoro_timer", "inter_combo_meter"))

        if mode == "inter_music_typing_hybrid":
            self._latest_hybrid_music = {}
            self.audio_requested.emit(True)
        elif prev_mode == "inter_music_typing_hybrid":
            self._latest_hybrid_music = {}
            self.audio_requested.emit(False)
            self.audio_meter.set_percent(0, auto_warn=False)

        self._save_state()
        info = self.rk.get_device_info()
        if info["available"] and info["writable"]:
            self._ensure_stream_worker(info["device_path_obj"])
        self._start_key_worker()
        self._inter_timer.start(75)
        self._on_inter_tick()

    def _on_inter_tick(self):
        if self._inter_mode == "off":
            self._inter_timer.stop()
            return
        raw_per_key = self._inter_engine.compute_frame(
            self._inter_mode,
            music_frame=self._latest_hybrid_music if self._inter_mode == "inter_music_typing_hybrid" else None,
            cpu_temp=self._cpu_temp,
            gpu_temp=self._gpu_temp,
        )
        alpha = 0.65 if self._inter_mode in ("inter_crosshair_laser", "inter_key_type_ripple", "inter_whack_a_key") else 0.48
        per_key = self._smooth_per_key_map(raw_per_key, alpha=alpha)
        bright = max(1, self._state.get("brightness", 5))
        self.preview.set_state({**self._state, "mode_bit": 14, "brightness": bright, "per_key": per_key})
        info = self.rk.get_device_info()
        if info["available"] and info["writable"]:
            self._ensure_stream_worker(info["device_path_obj"])
            bufs = self.rk.build_live_frame_buffers(per_key, brightness=bright)
            self._stream_worker.submit_packets(bufs)
        summary = self._inter_engine.get_status_summary(self._inter_mode)
        if self._key_worker is not None:
            self.inter_status_lbl.setText(f"● {summary}")
        elif self._inter_mode in ("inter_whack_a_key", "inter_pomodoro_timer", "inter_telemetry_edge"):
            self.inter_status_lbl.setText(f"{summary} (Preview/Click)")

    def _stop_screen_worker(self):
        if self._screen_worker is not None:
            self._screen_worker.stop()
            self._screen_worker = None

    def update_live_temps(self, cpu_temp: int, gpu_temp: int):
        self._cpu_temp = int(cpu_temp or 55)
        self._gpu_temp = int(gpu_temp or 50)
        info = self.rk.get_device_info()
        now_writable = bool(info["available"] and info["writable"])
        if self._was_rk_writable is False and now_writable:
            # Device was just plugged back in -> auto-restore active mode after MCU USB boot settle
            QTimer.singleShot(350, self._reapply_current_on_plug)
        elif self._was_rk_writable is True and not info["available"]:
            self.refresh_device_status()
        self._was_rk_writable = now_writable

    def _on_sw_anim_changed(self):
        mode = self.sw_anim_combo.currentData()
        self._sw_anim_mode = mode
        if mode == "off":
            self._sw_timer.stop()
            self._stop_screen_worker()
            self._save_state()
            if self._music_mode == "off" and self._inter_mode == "off":
                self.stop_stream()
                self.apply_to_keyboard(silent=True)
            return

        if self._inter_mode != "off":
            self._reset_inter_mode_silent()

        if self._music_mode != "off":
            self.music_combo.blockSignals(True)
            self.music_combo.setCurrentIndex(0)
            self.music_combo.blockSignals(False)
            self._music_mode = "off"
            self.audio_requested.emit(False)
            self.audio_meter.set_percent(0, auto_warn=False)
            self.music_status_lbl.setText("Software Anim Active")
        self._save_state()
        self._beat_vel = 0.0
        self._latched_beat = 0.0
        self._latched_raw_beat = 0.0
        self._prev_raw_beat = 0.0
        self._prev_scaled_rms = 0.0

        info = self.rk.get_device_info()
        if info["available"] and not info["writable"]:
            ans = QMessageBox.question(
                self,
                "Passwordless USB Access Needed",
                "Custom 61-key RK61 animations need direct HID write access (udev rule 65-rk61-rgb.rules).\n\nInstall/update the udev rule now?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans == QMessageBox.StandardButton.Yes:
                self._on_install_udev()
                info = self.rk.get_device_info()

        if info["available"] and info["writable"]:
            # Stream via volatile 0x06 0x00 RAM reports (no EEPROM flash write or global blink)
            self._ensure_stream_worker(info["device_path_obj"])

        if mode in ("sw_screen_zones", "sw_screen_ambient"):
            self._sw_timer.stop()
            if self._screen_worker is None:
                token = str(self.engine.config.get("screen_cast_token", ""))
                self.music_status_lbl.setText("Select screen to mirror...")
                self.music_status_lbl.setStyleSheet("color: #00c3ff; font-size: 11px; font-weight: bold;")
                self._screen_worker = ScreenAmbientWorker(restore_token=token, parent=self)
                self._screen_worker.token_ready.connect(self._on_screen_token)
                self._screen_worker.status_ready.connect(
                    lambda _s: (
                        self.music_status_lbl.setText("● Screen Ambilight Active"),
                        self.music_status_lbl.setStyleSheet("color: #00d26a; font-size: 11px; font-weight: bold;"),
                    )
                )
                self._screen_worker.error_signal.connect(self._on_screen_error)
                self._screen_worker.frame_ready.connect(self._on_screen_frame)
                self._screen_worker.start()
            return

        self._stop_screen_worker()
        self._user_anim_elapsed = 0.0
        self._sw_timer.start(85)
        self._on_sw_anim_tick()

    def _on_screen_token(self, token: str):
        if token:
            self.engine.config["screen_cast_token"] = token
            self.engine.save_config()

    def _on_screen_error(self, msg: str):
        self.music_status_lbl.setText(f"Screen: {msg[:38]}")
        self.music_status_lbl.setStyleSheet("color: #ffaa00; font-size: 11px; font-weight: bold;")
        self.sw_anim_combo.blockSignals(True)
        self.sw_anim_combo.setCurrentIndex(0)
        self.sw_anim_combo.blockSignals(False)
        self._sw_anim_mode = "off"
        self._stop_screen_worker()

    def _on_screen_frame(self, grid_bytes: bytes):
        if self._sw_anim_mode not in ("sw_screen_zones", "sw_screen_ambient"):
            return
        now = time.monotonic()
        if now - self._last_usb_send < 0.080:
            return
        self._last_usb_send = now

        raw_per_key = compute_rk61_screen_frame(self._sw_anim_mode, grid_bytes)
        per_key = self._smooth_per_key_map(raw_per_key, alpha=0.45)
        bright = max(1, self._state.get("brightness", 5))
        preview_cfg = {
            **self._state,
            "mode_bit": 14,
            "brightness": bright,
            "per_key": per_key,
        }
        self.preview.set_state(preview_cfg)
        info = self.rk.get_device_info()
        if info["available"] and info["writable"]:
            self._ensure_stream_worker(info["device_path_obj"])
            bufs = self.rk.build_live_frame_buffers(per_key, brightness=bright)
            self._stream_worker.submit_packets(bufs)

    def _smooth_per_key_map(self, target_map: Dict[str, str], alpha: float = 0.35) -> Dict[str, str]:
        """Interpolates per-key RGB values smoothly over time so color/brightness transitions glide."""
        out: Dict[str, str] = {}
        inv = 1.0 - alpha
        for k, hx in target_map.items():
            s = hx.lstrip("#")
            tr, tg, tb = int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
            pr, pg, pb = self._smooth_keys.get(k, (0.0, 0.0, 0.0))
            nr = pr * inv + tr * alpha
            ng = pg * inv + tg * alpha
            nb = pb * inv + tb * alpha
            if nr < 2.0 and tr == 0:
                nr = 0.0
            if ng < 2.0 and tg == 0:
                ng = 0.0
            if nb < 2.0 and tb == 0:
                nb = 0.0
            self._smooth_keys[k] = (nr, ng, nb)
            out[k] = f"#{min(255, round(nr)):02X}{min(255, round(ng)):02X}{min(255, round(nb)):02X}"
        return out

    def _on_sw_anim_tick(self):
        if self._sw_anim_mode == "off":
            self._sw_timer.stop()
            return
        pct = self.sw_speed_slider.value()  # 0..200% (100% = previous max 10/10 = 0.25 phase step; 200% = 2x overdrive)
        if self._sw_anim_mode.startswith("user:"):
            anim_id = self._sw_anim_mode.split(":", 1)[1]
            user_anim = self._find_user_animation(anim_id)
            if user_anim is None:
                self.sw_anim_combo.setCurrentIndex(0)
                return
            self._user_anim_elapsed += 0.085 * (pct / 100.0)
            raw_per_key = compute_user_animation_frame(user_anim, self._user_anim_elapsed)
            alpha_sw = 0.88 if user_anim.get("transition") == "step" else 0.55
        else:
            self._sw_phase = (self._sw_phase + 0.0025 * pct) % (2.0 * math.pi * 100.0)
            pal = self.palette_combo.currentData()
            raw_per_key = compute_rk61_sw_frame(
                self._sw_anim_mode,
                self._sw_phase,
                self._brush_color,
                palette=pal,
                cpu_temp=self._cpu_temp,
                gpu_temp=self._gpu_temp,
            )
            base_alpha = 0.50 if self._sw_anim_mode in ("sw_rk_rog_sleep", "sw_rk_heartbeat", "sw_rk_lightning", "sw_rk_cyber_glitch") else 0.38
            alpha_sw = min(0.88, base_alpha + max(0.0, (pct - 100) / 100.0) * 0.30)
        per_key = self._smooth_per_key_map(raw_per_key, alpha=alpha_sw)
        preview_cfg = {
            **self._state,
            "mode_bit": 14,
            "brightness": max(1, self._state.get("brightness", 5)),
            "per_key": per_key,
        }
        self.preview.set_state(preview_cfg)
        info = self.rk.get_device_info()
        if info["available"] and info["writable"]:
            self._ensure_stream_worker(info["device_path_obj"])
            bufs = self.rk.build_live_frame_buffers(per_key, brightness=max(1, self._state.get("brightness", 5)))
            self._stream_worker.submit_packets(bufs)

    def _ensure_stream_worker(self, hidraw_path: str):
        if self._stream_worker is None:
            self._stream_worker = Rk61HidStreamWorker(self)
            self._stream_worker.set_device_path(hidraw_path)
            self._stream_worker.start()
        else:
            self._stream_worker.set_device_path(hidraw_path)

    def _on_music_mode_changed(self):
        mode = self.music_combo.currentData()
        self._music_mode = mode
        if mode == "off":
            self.stop_stream()
            self.audio_meter.set_percent(0, auto_warn=False)
            self.music_status_lbl.setText("Idle")
            self.music_status_lbl.setStyleSheet("color: #8f9bb8; font-size: 11px;")
            self.audio_requested.emit(False)
            self._save_state()
            self.apply_to_keyboard(silent=True)
            return

        if self._inter_mode != "off":
            self._reset_inter_mode_silent()

        if self._sw_anim_mode != "off":
            self.sw_anim_combo.blockSignals(True)
            self.sw_anim_combo.setCurrentIndex(0)
            self.sw_anim_combo.blockSignals(False)
            self._sw_anim_mode = "off"
            self._sw_timer.stop()
            self._stop_screen_worker()
        self._save_state()
        self._beat_vel = 0.0
        self._latched_beat = 0.0
        self._latched_raw_beat = 0.0
        self._prev_raw_beat = 0.0
        self._prev_scaled_rms = 0.0

        info = self.rk.get_device_info()
        if info["available"] and not info["writable"]:
            ans = QMessageBox.question(
                self,
                "Passwordless USB Access Needed",
                "RK61 Music Reactive needs direct HID write access (udev rule 65-rk61-rgb.rules) so it never prompts for passwords.\n\nInstall/update the udev rule now?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans == QMessageBox.StandardButton.Yes:
                self._on_install_udev()
                info = self.rk.get_device_info()

        if info["available"] and info["writable"]:
            # Enter volatile 0x06 0x00 live RAM streaming immediately without touching flash preset registers
            self._frame_count = 0
            self._was_silent = False
            self._ensure_stream_worker(info["device_path_obj"])
            self.music_status_lbl.setText("● Live Music Active (0x06 RAM)")
            self.music_status_lbl.setStyleSheet("color: #00d26a; font-size: 11px; font-weight: bold;")
        else:
            self.music_status_lbl.setText("Preview only (connect RK61 via USB cable)")
            self.music_status_lbl.setStyleSheet("color: #ffaa00; font-size: 11px; font-weight: bold;")
        self.audio_requested.emit(True)

    def on_audio_spectrum(self, bands: List[float], rms: float, beat: float):
        is_hybrid = self._inter_mode == "inter_music_typing_hybrid"
        if self._music_mode == "off" and not is_hybrid:
            return
        gain = (self.sens_slider.value() / 10.0) ** 1.15
        scaled_bands = [min(1.0, b * gain) for b in bands]
        scaled_rms = min(1.0, rms * gain)
        scaled_beat = min(1.0, beat * gain)
        self._latched_beat = max(self._latched_beat, scaled_beat)
        self._latched_raw_beat = max(self._latched_raw_beat, beat)
        self.audio_meter.set_percent(max(scaled_rms, max(scaled_bands) * 0.85, scaled_beat) * 100.0, auto_warn=False)

        if is_hybrid:
            now_h = time.monotonic()
            if beat >= 0.54 and (now_h - self._last_beat_jump_t) >= 0.14:
                self._beat_idx = (self._beat_idx + 1) % 1000000
                self._last_beat_jump_t = now_h
                self._beat_vel = max(self._beat_vel, min(1.4, 0.72 + beat * 0.65))
            self._beat_vel = min(1.4, self._beat_vel * 0.65)
            self._music_phase = (self._music_phase + self._beat_vel * 0.38) % (2.0 * math.pi * 100.0)
            self._latest_hybrid_music = compute_rk61_music_frame(
                "music_eq_mirror",
                scaled_bands,
                scaled_rms,
                self._latched_beat,
                self._music_phase,
                self._brush_color,
                palette=self.palette_combo.currentData(),
                beat_idx=self._beat_idx,
            )
            self._latched_beat *= 0.85
            self._latched_raw_beat = 0.0
            return

        pace_val = self.pace_slider.value()  # 1..10
        # Unified volatile 0x06 0x00 RAM stream (~62ms burst w/ 1.5ms gaps -> ~28% bus headroom at Snappy 10):
        #   Calm (1): 120ms (~8.3 FPS) -> Smooth (6): 94ms (~10.6 FPS) -> Snappy (10): 74ms (~13.5 FPS)
        now = time.monotonic()
        min_interval = 0.120 - (pace_val - 1) * (0.046 / 9.0)
        if now - self._last_usb_send < min_interval:
            return
        self._last_usb_send = now

        frame_beat = self._latched_beat
        raw_beat = self._latched_raw_beat
        self._latched_beat = 0.0
        self._latched_raw_beat = 0.0

        # Beat-driven kinetic phase: steps/lunges ONLY on real beats or volume transients (zero constant timer drift)
        beat_fired = raw_beat >= 0.54 and (
            raw_beat > self._prev_raw_beat + 0.05 or (now - self._last_beat_jump_t) >= 0.24
        )
        if beat_fired and (now - self._last_beat_jump_t) >= 0.14:
            self._beat_idx = (self._beat_idx + 1) % 1000000
            self._last_beat_jump_t = now
            self._beat_vel = max(self._beat_vel, min(1.4, 0.72 + raw_beat * 0.65))
        self._prev_raw_beat = raw_beat

        d_rms = max(0.0, scaled_rms - self._prev_scaled_rms)
        self._prev_scaled_rms = scaled_rms
        self._beat_vel = min(1.4, self._beat_vel * 0.60 + d_rms * 1.15)
        if scaled_rms < 0.02 and max(scaled_bands) < 0.03:
            self._beat_vel = 0.0
        else:
            self._music_phase = (self._music_phase + self._beat_vel * 0.52) % (2.0 * math.pi * 100.0)

        raw_per_key = compute_rk61_music_frame(
            self._music_mode,
            scaled_bands,
            scaled_rms,
            frame_beat,
            self._music_phase,
            self._brush_color,
            palette=self.palette_combo.currentData(),
            beat_idx=self._beat_idx,
        )

        ema_alpha = 0.24 + (pace_val - 1) * (0.36 / 9.0)
        per_key = self._smooth_per_key_map(raw_per_key, alpha=ema_alpha)

        is_silent = max(scaled_bands) < 0.03 and scaled_rms < 0.025 and all(v == "#000000" for v in per_key.values())
        if is_silent and self._was_silent:
            return
        self._was_silent = is_silent

        bright = max(1, self._state.get("brightness", 5))
        preview_cfg = {
            **self._state,
            "mode_bit": 14,
            "brightness": bright,
            "per_key": per_key,
        }
        self.preview.set_state(preview_cfg)

        info = self.rk.get_device_info()
        if info["available"] and info["writable"]:
            self._ensure_stream_worker(info["device_path_obj"])
            self._frame_count += 1
            bufs = self.rk.build_live_frame_buffers(per_key, brightness=bright)
            self._stream_worker.submit_packets(bufs)

    def _on_snapshot_frame(self, silent: bool = False):
        """Captures the current live preview frame and saves it to RK61 onboard memory."""
        snap = {k: v for k, v in (self.preview.per_key or {}).items() if v}
        if not snap:
            snap = dict(self._state.get("per_key", {}))
            if not snap:
                for _, b_idx, *_ in RK61_KEYS:
                    snap[str(b_idx)] = self._brush_color

        self.stop_stream()
        if self._music_mode != "off":
            self._music_mode = "off"
            self.music_combo.blockSignals(True)
            self.music_combo.setCurrentIndex(0)
            self.music_combo.blockSignals(False)
            self.audio_requested.emit(False)
            self.audio_meter.set_percent(0, auto_warn=False)
        if self._sw_anim_mode != "off":
            self._sw_anim_mode = "off"
            self.sw_anim_combo.blockSignals(True)
            self.sw_anim_combo.setCurrentIndex(0)
            self.sw_anim_combo.blockSignals(False)
        if self._inter_mode != "off":
            self._reset_inter_mode_silent()

        self._state["mode_bit"] = 14
        self._state["per_key"] = snap
        self._sync_ui()
        self.music_status_lbl.setText("● Snapshot Saved to Flash")
        self.music_status_lbl.setStyleSheet("color: #00d4ff; font-size: 11px; font-weight: bold;")
        self.apply_to_keyboard(silent=silent)

    def apply_to_keyboard(self, silent: bool = False):
        self._save_state()
        ok, msg = self.rk.apply_config(self._state, allow_pkexec=True)
        self.refresh_device_status()
        if not ok and not silent:
            QMessageBox.warning(self, "RK61 RGB Error", msg)
        elif ok:
            self.device_badge.setText(f"● RK61 APPLIED")
