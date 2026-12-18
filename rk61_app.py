#!/usr/bin/env python3
"""
RK61 RGB Studio — Standalone Open-Source RGB Controller for Royal Kludge RK61 (258A:00E1)
Cross-platform PySide6 GUI supporting:
  - Interactive 61-key per-key RGB painter & 21 onboard flash hardware modes
  - Real-time volatile RAM streaming (0x06 0x00) at ~13.5 FPS with zero flash wear
  - 36 Audio-Reactive FFT visualizations with beat onset detection & 12 palettes
  - 35 Custom 61-key animations (0%–200% speed, Vaporwave/Vice City, Thermal Sync)
  - Live Screen Ambilight mirroring (Wayland PipeWire on Linux, GDI/DXGI on Windows)
  - Auto-save, hot-plug mode restoration & onboard frame snapshot
"""

import os
import sys
import glob
import json
import argparse
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QTimer, QRectF
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QAction, QLinearGradient
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QScrollArea, QSystemTrayIcon, QMenu, QCheckBox
)

from rk61_widget import Rk61RgbPanel
from rk61_animator import AudioSpectrumWorker


STUDIO_STYLESHEET = """
QMainWindow {
    background-color: #07090e;
}
QWidget {
    color: #e4e8f2;
    font-family: 'Segoe UI', 'Inter', 'Noto Sans', 'Ubuntu', sans-serif;
    font-size: 13px;
}
QScrollArea {
    border: none;
    background-color: transparent;
}
QScrollBar:vertical {
    background: #0a0d14;
    width: 7px;
    border-radius: 3px;
}
QScrollBar::handle:vertical {
    background: #28324c;
    border-radius: 3px;
    min-height: 28px;
}
QScrollBar::handle:vertical:hover {
    background: #ff003c;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
QFrame#card {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #121726, stop:1 #0d111d);
    border: 1px solid #1d253a;
    border-radius: 10px;
}
QFrame#subcard {
    background-color: #0a0e18;
    border: 1px solid #192033;
    border-radius: 8px;
}
QFrame#hud_bar {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0d111c, stop:1 #111625);
    border: 1px solid #1c2438;
    border-bottom: 2px solid #7a0924;
    border-radius: 10px;
}
QPushButton {
    background-color: #161d2f;
    color: #ffffff;
    border: 1px solid #283350;
    border-radius: 6px;
    padding: 8px 14px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #202942;
    border: 1px solid #ff003c;
}
QPushButton:pressed {
    background-color: #ff003c;
    color: #ffffff;
}
QPushButton#rog_red_btn {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #ff003c, stop:1 #d9002f);
    color: #ffffff;
    border: 1px solid #ff4770;
    font-weight: bold;
}
QPushButton#rog_red_btn:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #ff1f52, stop:1 #e60033);
    border: 1px solid #ffffff;
}
QComboBox {
    background-color: #121727;
    color: #ffffff;
    border: 1px solid #283350;
    border-radius: 6px;
    padding: 6px 10px;
    font-weight: 600;
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}
QComboBox QAbstractItemView {
    background-color: #101524;
    color: #ffffff;
    border: 1px solid #ff003c;
    selection-background-color: #ff003c;
}
QSlider::groove:horizontal {
    height: 8px;
    background: #141a2b;
    border-radius: 4px;
    border: 1px solid #232d47;
}
QSlider::sub-page:horizontal {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #ff003c, stop:1 #ff5277);
    border-radius: 4px;
}
QSlider::handle:horizontal {
    background: #ffffff;
    border: 2px solid #ff003c;
    width: 18px;
    margin-top: -6px;
    margin-bottom: -6px;
    border-radius: 9px;
}
QSlider::handle:horizontal:hover {
    background: #ff003c;
    border: 2px solid #ffffff;
}
"""


def _get_config_path() -> str:
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        cfg_dir = os.path.join(base, "RK61-RGB-Studio")
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
        cfg_dir = os.path.join(xdg, "rk61-rgb-studio")
    os.makedirs(cfg_dir, exist_ok=True)
    return os.path.join(cfg_dir, "config.json")


class ConfigStore:
    """Minimal JSON persistence adapter matching `engine.config` / `engine.save_config()`."""

    def __init__(self, path: Optional[str] = None):
        self.path = path or _get_config_path()
        self.config: Dict = {}
        self.load_config()

    def load_config(self):
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    self.config = data
            except Exception:
                self.config = {}

    def save_config(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = f"{self.path}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=2)
            os.replace(tmp, self.path)
        except Exception:
            pass


def make_rk61_icon(size: int = 128) -> QIcon:
    """Renders a crisp neon keyboard icon programmatically (cross-platform, zero asset loading issues)."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, QColor("#161d2f"))
    grad.setColorAt(1.0, QColor("#090c14"))
    p.setBrush(grad)
    p.setPen(QPen(QColor("#ff003c"), max(2.0, size * 0.045)))
    margin = size * 0.08
    p.drawRoundedRect(QRectF(margin, size * 0.22, size - 2 * margin, size * 0.56), size * 0.12, size * 0.12)

    key_colors = ["#ff003c", "#ff5500", "#00e5ff", "#a259ff"]
    rows = 3
    cols = 6
    pad_x = size * 0.15
    pad_y = size * 0.30
    area_w = size - 2 * pad_x
    area_h = size * 0.38
    kw = (area_w / cols) * 0.78
    kh = (area_h / rows) * 0.74
    for r in range(rows):
        for c in range(cols):
            x = pad_x + c * (area_w / cols)
            y = pad_y + r * (area_h / rows)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(key_colors[(r + c) % len(key_colors)]))
            if r == rows - 1 and c in (1, 2, 3, 4):
                if c == 1:
                    p.drawRoundedRect(QRectF(x, y, (area_w / cols) * 3.8, kh), 3, 3)
                continue
            p.drawRoundedRect(QRectF(x, y, kw, kh), 3, 3)

    p.end()
    return QIcon(pm)


def _read_cpu_temp_simple() -> int:
    """Best-effort generic CPU temperature helper for thermal-sync mode."""
    if not sys.platform.startswith("linux"):
        return 55
    best = 0
    for tz in sorted(glob.glob("/sys/class/thermal/thermal_zone*/temp")):
        try:
            with open(tz, "r", encoding="utf-8") as f:
                val = int(f.read().strip())
            c = val // 1000 if val > 1000 else val
            if 15 <= c <= 115:
                best = max(best, c)
        except Exception:
            pass
    return best or 55


class Rk61StudioWindow(QMainWindow):
    """Main standalone window hosting Rk61RgbPanel, audio spectrum worker & system tray."""

    def __init__(self, start_in_tray: bool = False):
        super().__init__()
        self.store = ConfigStore()
        self._audio_worker: Optional[AudioSpectrumWorker] = None
        self._needs_audio = False
        self._force_quit = False

        self.setWindowTitle("RK61 RGB Studio")
        self.setMinimumSize(1020, 740)
        self.resize(1140, 840)
        self.setStyleSheet(STUDIO_STYLESHEET)

        icon = make_rk61_icon()
        self.setWindowIcon(icon)

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # Header HUD bar
        hud = QWidget()
        hud.setObjectName("hud_bar")
        hl = QHBoxLayout(hud)
        hl.setContentsMargins(16, 10, 16, 10)
        hl.setSpacing(12)

        brand = QLabel("RK61 RGB STUDIO")
        brand.setStyleSheet("font-size: 16px; font-weight: 800; color: #ff2a55; letter-spacing: 1.5px;")
        sub = QLabel("SinoWealth 258A:00E1  •  0x06 RAM Live Streamer")
        sub.setStyleSheet("font-size: 11px; color: #8f9bb8;")

        self.tray_chk = QCheckBox("Minimize to tray")
        self.tray_chk.setChecked(bool(self.store.config.get("minimize_to_tray", False)))
        self.tray_chk.toggled.connect(self._on_tray_toggled)

        hl.addWidget(brand)
        hl.addWidget(sub)
        hl.addStretch()
        hl.addWidget(self.tray_chk)
        root.addWidget(hud)

        # Scroll area wrapping Rk61RgbPanel
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.panel = Rk61RgbPanel(self.store)
        self.panel.audio_requested.connect(self._on_audio_requested)
        scroll.setWidget(self.panel)
        root.addWidget(scroll, stretch=1)

        # Periodic hot-plug + thermal sync tick (2s)
        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._on_poll_tick)
        self._poll_timer.start(2000)

        # System tray
        self.tray_icon: Optional[QSystemTrayIcon] = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_icon = QSystemTrayIcon(icon, self)
            menu = QMenu()
            show_act = QAction("Show RK61 RGB Studio", self)
            show_act.triggered.connect(self._show_window)
            quit_act = QAction("Quit", self)
            quit_act.triggered.connect(self._quit_app)
            menu.addAction(show_act)
            menu.addSeparator()
            menu.addAction(quit_act)
            self.tray_icon.setContextMenu(menu)
            self.tray_icon.activated.connect(self._on_tray_activated)
            self.tray_icon.show()

        if start_in_tray and self.tray_icon:
            QTimer.singleShot(0, self.hide)

    def _on_tray_toggled(self, checked: bool):
        self.store.config["minimize_to_tray"] = bool(checked)
        self.store.save_config()

    def _on_poll_tick(self):
        t = _read_cpu_temp_simple()
        self.panel.update_live_temps(t, t)

    def _on_audio_requested(self, active: bool):
        self._needs_audio = bool(active)
        if self._needs_audio and self._audio_worker is None:
            self._audio_worker = AudioSpectrumWorker(self)
            self._audio_worker.spectrum_ready.connect(self._on_audio_spectrum)
            self._audio_worker.error_signal.connect(
                lambda err: self.panel.music_status_lbl.setText(f"Audio error: {err}")
            )
            self._audio_worker.start()
        elif not self._needs_audio and self._audio_worker is not None:
            self._audio_worker.stop()
            self._audio_worker = None

    def _on_audio_spectrum(self, bands: List[float], rms: float, beat: float):
        self.panel.on_audio_spectrum(bands, rms, beat)

    def _show_window(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            if self.isVisible():
                self.hide()
            else:
                self._show_window()

    def _quit_app(self):
        self._force_quit = True
        self.close()

    def closeEvent(self, event):
        if (
            not self._force_quit
            and self.store.config.get("minimize_to_tray", False)
            and self.tray_icon
            and self.tray_icon.isVisible()
        ):
            event.ignore()
            self.hide()
            return

        self._poll_timer.stop()
        if self._audio_worker is not None:
            self._audio_worker.stop()
            self._audio_worker = None
        self.panel.stop_stream()
        if self.tray_icon:
            self.tray_icon.hide()
        event.accept()


def main() -> int:
    parser = argparse.ArgumentParser(description="RK61 RGB Studio")
    parser.add_argument("--tray", action="store_true", help="Start minimized in system tray")
    args, qt_args = parser.parse_known_args()

    app = QApplication([sys.argv[0]] + qt_args)
    app.setApplicationName("RK61 RGB Studio")
    win = Rk61StudioWindow(start_in_tray=args.tray)
    if not args.tray:
        win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
