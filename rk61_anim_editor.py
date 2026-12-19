#!/usr/bin/env python3
"""
RK61 RGB Studio - Keyframe Animation Maker GUI
Provides an interactive 61-key drag-to-paint canvas, timeline controls,
spatial shift/gradient tools, smooth/step tweening, live preview, and JSON import/export.
"""

import json
import time
from typing import Callable, Dict, List, Optional, Tuple

from PySide6 import QtCore, QtGui
from PySide6.QtCore import Qt, QRectF, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame,
    QComboBox, QCheckBox, QColorDialog, QMessageBox, QLineEdit,
    QSpinBox, QListWidget, QListWidgetItem, QFileDialog, QButtonGroup
)

from rk61_hid import RK61_KEYS, parse_hex_color, rgb_to_hex
from rk61_presets import (
    build_animation_export_payload,
    compute_user_animation_frame,
    make_animation_id,
    parse_animation_import_payload,
    sanitize_animation,
    sanitize_per_key,
)


# Group RK61 keys into 5 physical rows sorted left-to-right for shift/gradient operations
def _build_rows() -> List[List[int]]:
    rows: List[List[Tuple[float, int]]] = [[], [], [], [], []]
    for _lbl, b_idx, x1, y1, x2, _y2 in RK61_KEYS:
        row_idx = min(4, max(0, round((y1 - 7) / 48.0)))
        cx = (x1 + x2) / 2.0
        rows[row_idx].append((cx, b_idx))
    return [[b for _, b in sorted(r, key=lambda t: t[0])] for r in rows]


_RK61_ROWS: List[List[int]] = _build_rows()

_QUICK_SWATCHES = [
    "#FF003C", "#FF6B00", "#FFD000", "#00E676",
    "#00D4FF", "#3D5AFE", "#D500F9", "#FFFFFF",
]


class Rk61PaintCanvas(QWidget):
    """Interactive 61-key canvas supporting click/drag painting, right-click erase, and onion skin."""

    frame_changed = Signal()
    color_picked = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._per_key: Dict[str, str] = {}
        self._onion_key: Dict[str, str] = {}
        self._show_onion: bool = True
        self._preview_mode: bool = False
        self._preview_key: Dict[str, str] = {}
        self._tool: str = "paint"  # paint | erase | picker
        self._brush_color: str = "#FF003C"
        self._drag_button: Optional[Qt.MouseButton] = None
        self._last_drag_key: Optional[int] = None
        self._key_rects: List[Tuple[int, str, QRectF]] = []

        self.setMinimumHeight(205)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def set_frame_data(self, per_key: Dict[str, str], onion_key: Optional[Dict[str, str]] = None):
        self._per_key = dict(per_key)
        self._onion_key = dict(onion_key or {})
        self.update()

    def get_frame_data(self) -> Dict[str, str]:
        return dict(self._per_key)

    def set_preview_frame(self, active: bool, per_key: Optional[Dict[str, str]] = None):
        self._preview_mode = active
        self._preview_key = dict(per_key or {}) if active else {}
        self.update()

    def set_tool(self, tool: str):
        self._tool = tool

    def set_brush_color(self, hex_col: str):
        self._brush_color = hex_col.upper()

    def set_show_onion(self, enabled: bool):
        self._show_onion = bool(enabled)
        self.update()

    def _hit_test(self, pos: QtCore.QPointF) -> Optional[int]:
        for b_idx, _lbl, rect in self._key_rects:
            if rect.contains(pos):
                return b_idx
        return None

    def _apply_at(self, b_idx: int, button: Qt.MouseButton, is_initial_click: bool):
        if self._preview_mode:
            return
        ks = str(b_idx)
        if button == Qt.MouseButton.RightButton or self._tool == "erase":
            if ks in self._per_key:
                del self._per_key[ks]
                self.frame_changed.emit()
                self.update()
            return

        if self._tool == "picker":
            picked = self._per_key.get(ks, "#000000")
            if picked != "#000000":
                self.color_picked.emit(picked)
            return

        # Paint tool: toggle off only on single initial click of same color, drag always paints
        if is_initial_click and self._per_key.get(ks) == self._brush_color:
            del self._per_key[ks]
        elif self._per_key.get(ks) == self._brush_color:
            return
        else:
            self._per_key[ks] = self._brush_color
        self.frame_changed.emit()
        self.update()

    def mousePressEvent(self, event: QtGui.QMouseEvent):
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            self._drag_button = event.button()
            b_idx = self._hit_test(event.position())
            self._last_drag_key = b_idx
            if b_idx is not None:
                self._apply_at(b_idx, event.button(), is_initial_click=True)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent):
        if self._drag_button is None:
            return
        b_idx = self._hit_test(event.position())
        if b_idx is not None and b_idx != self._last_drag_key:
            self._last_drag_key = b_idx
            self._apply_at(b_idx, self._drag_button, is_initial_click=False)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent):
        if event.button() == self._drag_button:
            self._drag_button = None
            self._last_drag_key = None

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()

        deck = QRectF(8, 6, w - 16, h - 12)
        painter.setBrush(QColor("#0a0d16"))
        painter.setPen(QPen(QColor("#00d4ff" if self._preview_mode else "#202942"), 1.5))
        painter.drawRoundedRect(deck, 10, 10)

        pad_x, pad_y = 20.0, 16.0
        avail_w = w - 2 * pad_x
        avail_h = h - 2 * pad_y
        sc = min(avail_w / 708.0, avail_h / 238.0)
        ox = pad_x + (avail_w - 708.0 * sc) / 2.0
        oy = pad_y + (avail_h - 238.0 * sc) / 2.0

        self._key_rects.clear()
        painter.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        active_map = self._preview_key if self._preview_mode else self._per_key

        for lbl, b_idx, x1, y1, x2, y2 in RK61_KEYS:
            rect = QRectF(
                ox + x1 * sc,
                oy + y1 * sc,
                max(12.0, (x2 - x1) * sc),
                max(12.0, (y2 - y1) * sc),
            )
            self._key_rects.append((b_idx, lbl, rect))

            ks = str(b_idx)
            hx = active_map.get(ks, "#000000")
            if hx and hx.upper() != "#000000":
                col = QColor(hx)
                fill = QColor(col)
                fill.setAlpha(75)
                pen = QPen(col, 1.5)
                txt_col = QColor("#eef3ff")
            elif not self._preview_mode and self._show_onion and self._onion_key.get(ks):
                ocol = QColor(self._onion_key[ks])
                fill = QColor(ocol)
                fill.setAlpha(24)
                ocol.setAlpha(110)
                pen = QPen(ocol, 1.0, Qt.PenStyle.DashLine)
                txt_col = QColor("#7d89a3")
            else:
                fill = QColor("#121725")
                pen = QPen(QColor("#222c45"), 1.1)
                txt_col = QColor("#64708c")

            painter.setBrush(fill)
            painter.setPen(pen)
            painter.drawRoundedRect(rect, 4, 4)
            painter.setPen(txt_col)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, lbl)

        painter.end()


class Rk61AnimationMaker(QWidget):
    """Keyframe animation editor tab for creating, previewing, saving & exporting RK61 animations."""

    animations_changed = Signal()
    use_animation_requested = Signal(str)  # emits "user:<id>"
    live_preview_frame = Signal(dict)        # emits {bIndex: hex} when streaming to RK61

    def __init__(self, get_animations_cb: Callable[[], List[Dict]], save_animations_cb: Callable[[List[Dict]], None], parent=None):
        super().__init__(parent)
        self._get_animations = get_animations_cb
        self._save_animations = save_animations_cb

        self._animations: List[Dict] = [sanitize_animation(a) for a in self._get_animations()]
        self._current_anim: Dict = (
            json.loads(json.dumps(self._animations[0]))
            if self._animations
            else self._make_blank_animation()
        )
        self._cur_frame_idx: int = 0
        self._brush_color: str = "#FF003C"
        self._playing: bool = False
        self._play_started_at: float = 0.0

        self._play_timer = QTimer(self)
        self._play_timer.timeout.connect(self._on_play_tick)

        self._build_ui()
        self._refresh_anim_combo()
        self._load_anim_into_ui(self._current_anim, select_frame=0)

    @staticmethod
    def _make_blank_animation(name: str = "New Animation") -> Dict:
        return sanitize_animation({
            "id": make_animation_id(),
            "name": name,
            "loop_mode": "loop",
            "transition": "smooth",
            "frames": [{"duration_ms": 250, "per_key": {}}],
        })

    def reload_from_store(self):
        """Reload saved animations list from config (e.g. after importing a mode)."""
        self._animations = [sanitize_animation(a) for a in self._get_animations()]
        self._refresh_anim_combo()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        combo_style = (
            "QComboBox { background-color: #121727; color: #ffffff; border: 1px solid #27324f; "
            "border-radius: 6px; padding: 5px 10px; font-weight: 600; }"
            "QComboBox QAbstractItemView { background-color: #121727; color: #ffffff; selection-background-color: #ff003c; }"
        )

        # 1. Library & File Bar
        lib_card = QFrame()
        lib_card.setObjectName("card")
        ll = QVBoxLayout(lib_card)
        ll.setContentsMargins(16, 10, 16, 10)
        ll.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        hdr = QLabel("ANIMATION MAKER")
        hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #00d4ff; letter-spacing: 1px;")

        self.anim_combo = QComboBox()
        self.anim_combo.setStyleSheet(combo_style)
        self.anim_combo.currentIndexChanged.connect(self._on_anim_combo_selected)

        new_btn = QPushButton("New")
        new_btn.clicked.connect(self._on_new_anim)
        save_btn = QPushButton("Save")
        save_btn.setObjectName("rog_red_btn")
        save_btn.clicked.connect(self._on_save_anim)
        del_btn = QPushButton("Delete")
        del_btn.clicked.connect(self._on_delete_anim)
        exp_btn = QPushButton("Export...")
        exp_btn.clicked.connect(self._on_export_anim)
        imp_btn = QPushButton("Import...")
        imp_btn.clicked.connect(self._on_import_anim)
        use_btn = QPushButton("Use in Studio")
        use_btn.setStyleSheet(
            "QPushButton { background-color: #13223b; color: #00e676; border: 1px solid #00c853; "
            "border-radius: 6px; padding: 6px 12px; font-weight: bold; } "
            "QPushButton:hover { background-color: #1a334d; }"
        )
        use_btn.clicked.connect(self._on_use_in_studio)

        top_row.addWidget(hdr)
        top_row.addWidget(self.anim_combo, stretch=1)
        top_row.addWidget(new_btn)
        top_row.addWidget(save_btn)
        top_row.addWidget(del_btn)
        top_row.addWidget(exp_btn)
        top_row.addWidget(imp_btn)
        top_row.addWidget(use_btn)
        ll.addLayout(top_row)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(10)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Animation name...")
        self.name_edit.setStyleSheet(
            "background-color: #121727; color: #ffffff; border: 1px solid #27324f; "
            "border-radius: 6px; padding: 5px 10px;"
        )
        self.name_edit.textEdited.connect(self._on_meta_edited)

        self.loop_combo = QComboBox()
        self.loop_combo.setStyleSheet(combo_style)
        self.loop_combo.addItem("Loop: Repeat", "loop")
        self.loop_combo.addItem("Loop: Ping-Pong", "ping_pong")
        self.loop_combo.currentIndexChanged.connect(self._on_meta_edited)

        self.trans_combo = QComboBox()
        self.trans_combo.setStyleSheet(combo_style)
        self.trans_combo.addItem("Transition: Smooth Fade", "smooth")
        self.trans_combo.addItem("Transition: Step Cut", "step")
        self.trans_combo.currentIndexChanged.connect(self._on_meta_edited)

        meta_row.addWidget(QLabel("Name:"))
        meta_row.addWidget(self.name_edit, stretch=1)
        meta_row.addWidget(self.loop_combo)
        meta_row.addWidget(self.trans_combo)
        ll.addLayout(meta_row)
        root.addWidget(lib_card)

        # 2. Interactive Canvas + Paint Tools
        canvas_card = QFrame()
        canvas_card.setObjectName("card")
        cl = QVBoxLayout(canvas_card)
        cl.setContentsMargins(16, 12, 16, 12)
        cl.setSpacing(8)

        tool_row = QHBoxLayout()
        tool_row.setSpacing(6)

        self.paint_btn = QPushButton("Paint")
        self.erase_btn = QPushButton("Erase")
        self.picker_btn = QPushButton("Eyedropper")
        self._tool_group = QButtonGroup(self)
        for btn, mode in ((self.paint_btn, "paint"), (self.erase_btn, "erase"), (self.picker_btn, "picker")):
            btn.setCheckable(True)
            self._tool_group.addButton(btn)
            btn.clicked.connect(lambda _=False, m=mode: self._select_tool(m))
        self.paint_btn.setChecked(True)

        self.brush_btn = QPushButton("Brush")
        self.brush_btn.clicked.connect(self._pick_brush_color)

        tool_row.addWidget(self.paint_btn)
        tool_row.addWidget(self.erase_btn)
        tool_row.addWidget(self.picker_btn)
        tool_row.addWidget(self.brush_btn)

        for hx in _QUICK_SWATCHES:
            sw = QPushButton()
            sw.setFixedSize(22, 22)
            sw.setToolTip(f"Set brush to {hx}")
            sw.setStyleSheet(f"background-color: {hx}; border: 1px solid #3c486b; border-radius: 4px; padding: 0;")
            sw.clicked.connect(lambda _=False, c=hx: self._set_brush_color(c))
            tool_row.addWidget(sw)

        tool_row.addStretch()
        self.onion_chk = QCheckBox("Onion Skin")
        self.onion_chk.setChecked(True)
        self.onion_chk.toggled.connect(self._on_onion_toggled)
        tool_row.addWidget(self.onion_chk)
        cl.addLayout(tool_row)

        self.canvas = Rk61PaintCanvas()
        self.canvas.frame_changed.connect(self._on_canvas_frame_changed)
        self.canvas.color_picked.connect(self._on_color_picked)
        cl.addWidget(self.canvas)

        frame_ops = QHBoxLayout()
        frame_ops.setSpacing(6)
        fill_btn = QPushButton("Fill Frame")
        fill_btn.clicked.connect(self._fill_frame)
        clear_btn = QPushButton("Clear Frame")
        clear_btn.clicked.connect(self._clear_frame)
        grad_btn = QPushButton("Rainbow Wave")
        grad_btn.setToolTip("Fill this frame with a horizontal rainbow gradient")
        grad_btn.clicked.connect(self._fill_rainbow_frame)
        sh_l = QPushButton("Shift ◀")
        sh_l.clicked.connect(lambda: self._shift_frame(-1, 0))
        sh_r = QPushButton("Shift ▶")
        sh_r.clicked.connect(lambda: self._shift_frame(1, 0))
        sh_u = QPushButton("Shift ▲")
        sh_u.clicked.connect(lambda: self._shift_frame(0, -1))
        sh_d = QPushButton("Shift ▼")
        sh_d.clicked.connect(lambda: self._shift_frame(0, 1))
        dup_sh_r = QPushButton("Dup + Shift ▶")
        dup_sh_r.setToolTip("Duplicate this frame and shift colors one column right")
        dup_sh_r.clicked.connect(self._dup_and_shift_right)

        for b in (fill_btn, clear_btn, grad_btn, sh_l, sh_r, sh_u, sh_d, dup_sh_r):
            b.setStyleSheet("padding: 5px 8px; font-size: 11px;")
            frame_ops.addWidget(b)
        frame_ops.addStretch()

        hint = QLabel("Drag to paint • Right-click to erase")
        hint.setStyleSheet("color: #7d89a3; font-size: 11px;")
        frame_ops.addWidget(hint)
        cl.addLayout(frame_ops)
        root.addWidget(canvas_card)

        # 3. Timeline & Playback Card
        tl_card = QFrame()
        tl_card.setObjectName("card")
        tl = QVBoxLayout(tl_card)
        tl.setContentsMargins(16, 10, 16, 10)
        tl.setSpacing(8)

        tl_top = QHBoxLayout()
        tl_top.setSpacing(6)
        tl_lbl = QLabel("TIMELINE FRAMES:")
        tl_lbl.setStyleSheet("font-weight: bold; font-size: 12px; color: #00d4ff;")

        add_f = QPushButton("+ Frame")
        add_f.clicked.connect(self._add_frame)
        dup_f = QPushButton("Duplicate")
        dup_f.clicked.connect(self._dup_frame)
        del_f = QPushButton("Delete Frame")
        del_f.clicked.connect(self._del_frame)
        mv_l = QPushButton("◀")
        mv_l.setFixedWidth(30)
        mv_l.clicked.connect(lambda: self._move_frame(-1))
        mv_r = QPushButton("▶")
        mv_r.setFixedWidth(30)
        mv_r.clicked.connect(lambda: self._move_frame(1))

        self.dur_spin = QSpinBox()
        self.dur_spin.setRange(50, 10000)
        self.dur_spin.setSingleStep(50)
        self.dur_spin.setSuffix(" ms")
        self.dur_spin.setStyleSheet(
            "background-color: #121727; color: #ffffff; border: 1px solid #27324f; "
            "border-radius: 6px; padding: 4px 8px;"
        )
        self.dur_spin.valueChanged.connect(self._on_duration_changed)

        self.play_btn = QPushButton("▶ Play Preview")
        self.play_btn.setObjectName("rog_red_btn")
        self.play_btn.clicked.connect(self._toggle_play)

        self.live_chk = QCheckBox("Stream to RK61")
        self.live_chk.setChecked(True)

        tl_top.addWidget(tl_lbl)
        tl_top.addWidget(add_f)
        tl_top.addWidget(dup_f)
        tl_top.addWidget(del_f)
        tl_top.addWidget(mv_l)
        tl_top.addWidget(mv_r)
        tl_top.addWidget(QLabel("Duration:"))
        tl_top.addWidget(self.dur_spin)
        tl_top.addStretch()
        tl_top.addWidget(self.live_chk)
        tl_top.addWidget(self.play_btn)
        tl.addLayout(tl_top)

        self.frame_list = QListWidget()
        self.frame_list.setFlow(QListWidget.Flow.LeftToRight)
        self.frame_list.setFixedHeight(64)
        self.frame_list.setSpacing(6)
        self.frame_list.setStyleSheet(
            "QListWidget { background-color: #0b0f1a; border: 1px solid #202942; border-radius: 8px; padding: 4px; }"
            "QListWidget::item { background-color: #141a2b; color: #dbe3f4; border: 1px solid #26314e; "
            "border-radius: 6px; padding: 6px 12px; font-weight: 600; }"
            "QListWidget::item:selected { background-color: #291321; border: 1.5px solid #ff003c; color: #ffffff; }"
        )
        self.frame_list.currentRowChanged.connect(self._on_frame_selected)
        tl.addWidget(self.frame_list)

        root.addWidget(tl_card)
        root.addStretch()
        self._set_brush_color(self._brush_color)

    def _select_tool(self, mode: str):
        self.canvas.set_tool(mode)

    def _set_brush_color(self, hex_col: str):
        self._brush_color = hex_col.upper()
        self.canvas.set_brush_color(self._brush_color)
        c = QColor(self._brush_color)
        lum = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
        fg = "#090b10" if lum > 145 else "#ffffff"
        self.brush_btn.setText(f"Brush: {self._brush_color}")
        self.brush_btn.setStyleSheet(
            f"background-color: {self._brush_color}; color: {fg}; border: 1px solid #ffffff; "
            "border-radius: 6px; padding: 5px 10px; font-weight: bold;"
        )
        if self.picker_btn.isChecked():
            self.paint_btn.setChecked(True)
            self.canvas.set_tool("paint")

    def _pick_brush_color(self):
        chosen = QColorDialog.getColor(QColor(self._brush_color), self, "Select Brush Color")
        if chosen.isValid():
            self._set_brush_color(chosen.name().upper())

    def _on_color_picked(self, hex_col: str):
        self._set_brush_color(hex_col)

    def _on_onion_toggled(self, checked: bool):
        self.canvas.set_show_onion(checked)

    def _refresh_anim_combo(self):
        self.anim_combo.blockSignals(True)
        self.anim_combo.clear()
        cur_id = self._current_anim.get("id")
        sel_idx = -1
        for i, anim in enumerate(self._animations):
            self.anim_combo.addItem(f"{anim['name']} ({len(anim['frames'])}f)", anim["id"])
            if anim["id"] == cur_id:
                sel_idx = i
        if sel_idx >= 0:
            self.anim_combo.setCurrentIndex(sel_idx)
        else:
            self.anim_combo.addItem(f"* {self._current_anim['name']} (Unsaved)", "__unsaved__")
            self.anim_combo.setCurrentIndex(self.anim_combo.count() - 1)
        self.anim_combo.blockSignals(False)

    def _on_anim_combo_selected(self, idx: int):
        anim_id = self.anim_combo.itemData(idx)
        if not anim_id or anim_id == "__unsaved__":
            return
        for anim in self._animations:
            if anim["id"] == anim_id:
                self._stop_play()
                self._load_anim_into_ui(json.loads(json.dumps(anim)), select_frame=0)
                break

    def _load_anim_into_ui(self, anim: Dict, select_frame: int = 0):
        self._current_anim = sanitize_animation(anim)
        self.name_edit.blockSignals(True)
        self.loop_combo.blockSignals(True)
        self.trans_combo.blockSignals(True)
        self.name_edit.setText(self._current_anim["name"])
        self.loop_combo.setCurrentIndex(max(0, self.loop_combo.findData(self._current_anim["loop_mode"])))
        self.trans_combo.setCurrentIndex(max(0, self.trans_combo.findData(self._current_anim["transition"])))
        self.name_edit.blockSignals(False)
        self.loop_combo.blockSignals(False)
        self.trans_combo.blockSignals(False)

        self._rebuild_frame_list(select_frame)
        self._refresh_anim_combo()

    def _rebuild_frame_list(self, select_idx: int):
        frames = self._current_anim["frames"]
        select_idx = max(0, min(len(frames) - 1, select_idx))
        self._cur_frame_idx = select_idx

        self.frame_list.blockSignals(True)
        self.frame_list.clear()
        for i, fr in enumerate(frames):
            lit = len(fr.get("per_key", {}))
            item = QListWidgetItem(f"F{i + 1}\n{fr['duration_ms']}ms • {lit}k")
            self.frame_list.addItem(item)
        self.frame_list.setCurrentRow(select_idx)
        self.frame_list.blockSignals(False)
        self._load_frame_into_canvas(select_idx)

    def _on_canvas_frame_changed(self):
        frames = self._current_anim["frames"]
        if 0 <= self._cur_frame_idx < len(frames):
            frames[self._cur_frame_idx]["per_key"] = self.canvas.get_frame_data()
        self._sync_frame_list_labels()

    def _sync_frame_list_labels(self):
        for i, fr in enumerate(self._current_anim["frames"]):
            item = self.frame_list.item(i)
            if item is not None:
                lit = len(fr.get("per_key", {}))
                item.setText(f"F{i + 1}\n{fr['duration_ms']}ms • {lit}k")

    def _load_frame_into_canvas(self, idx: int):
        frames = self._current_anim["frames"]
        idx = max(0, min(len(frames) - 1, idx))
        self._cur_frame_idx = idx
        fr = frames[idx]
        prev_pk = frames[idx - 1]["per_key"] if idx > 0 else {}
        self.canvas.set_frame_data(fr["per_key"], onion_key=prev_pk)

        self.dur_spin.blockSignals(True)
        self.dur_spin.setValue(int(fr.get("duration_ms", 250)))
        self.dur_spin.blockSignals(False)

    def _on_frame_selected(self, row: int):
        if row >= 0:
            self._stop_play()
            self._load_frame_into_canvas(row)

    def _on_meta_edited(self):
        self._current_anim["name"] = self.name_edit.text().strip() or "Custom Animation"
        self._current_anim["loop_mode"] = str(self.loop_combo.currentData() or "loop")
        self._current_anim["transition"] = str(self.trans_combo.currentData() or "smooth")

    def _on_duration_changed(self, val: int):
        frames = self._current_anim["frames"]
        if 0 <= self._cur_frame_idx < len(frames):
            frames[self._cur_frame_idx]["duration_ms"] = int(val)
            self._sync_frame_list_labels()

    def _cur_frame_dict(self) -> Dict[str, str]:
        return self._current_anim["frames"][self._cur_frame_idx]["per_key"]

    def _fill_frame(self):
        self._stop_play()
        pk = self._cur_frame_dict()
        for _, b_idx, *_ in RK61_KEYS:
            pk[str(b_idx)] = self._brush_color
        self._load_frame_into_canvas(self._cur_frame_idx)
        self._sync_frame_list_labels()

    def _clear_frame(self):
        self._stop_play()
        self._cur_frame_dict().clear()
        self._load_frame_into_canvas(self._cur_frame_idx)
        self._sync_frame_list_labels()

    def _fill_rainbow_frame(self):
        self._stop_play()
        pk = self._cur_frame_dict()
        pk.clear()
        for r_idx, row in enumerate(_RK61_ROWS):
            n = max(1, len(row) - 1)
            for c_idx, b_idx in enumerate(row):
                hue = int(((c_idx / n) * 300 + r_idx * 18) % 360)
                pk[str(b_idx)] = QColor.fromHsv(hue, 240, 255).name().upper()
        self._load_frame_into_canvas(self._cur_frame_idx)
        self._sync_frame_list_labels()

    def _shift_frame(self, dx: int, dy: int):
        self._stop_play()
        old = dict(self._cur_frame_dict())
        new_pk: Dict[str, str] = {}
        for r_idx, row in enumerate(_RK61_ROWS):
            nr = r_idx + dy
            if not (0 <= nr < len(_RK61_ROWS)):
                continue
            target_row = _RK61_ROWS[nr]
            for c_idx, b_idx in enumerate(row):
                col = old.get(str(b_idx))
                if not col:
                    continue
                if dx == 0:
                    mapped_idx = min(len(target_row) - 1, round(c_idx * (len(target_row) - 1) / max(1, len(row) - 1)))
                    new_pk[str(target_row[mapped_idx])] = col
                else:
                    nc = c_idx + dx
                    if 0 <= nc < len(target_row):
                        new_pk[str(target_row[nc])] = col
        pk = self._cur_frame_dict()
        pk.clear()
        pk.update(new_pk)
        self._load_frame_into_canvas(self._cur_frame_idx)
        self._sync_frame_list_labels()

    def _dup_and_shift_right(self):
        self._dup_frame()
        self._shift_frame(1, 0)

    def _add_frame(self):
        self._stop_play()
        frames = self._current_anim["frames"]
        dur = frames[self._cur_frame_idx]["duration_ms"] if frames else 250
        insert_at = self._cur_frame_idx + 1
        frames.insert(insert_at, {"duration_ms": dur, "per_key": {}})
        self._rebuild_frame_list(insert_at)

    def _dup_frame(self):
        self._stop_play()
        frames = self._current_anim["frames"]
        src = frames[self._cur_frame_idx]
        insert_at = self._cur_frame_idx + 1
        frames.insert(insert_at, {
            "duration_ms": src["duration_ms"],
            "per_key": dict(src["per_key"]),
        })
        self._rebuild_frame_list(insert_at)

    def _del_frame(self):
        self._stop_play()
        frames = self._current_anim["frames"]
        if len(frames) <= 1:
            self._clear_frame()
            return
        frames.pop(self._cur_frame_idx)
        self._rebuild_frame_list(min(self._cur_frame_idx, len(frames) - 1))

    def _move_frame(self, delta: int):
        self._stop_play()
        frames = self._current_anim["frames"]
        nxt = self._cur_frame_idx + delta
        if not (0 <= nxt < len(frames)):
            return
        frames[self._cur_frame_idx], frames[nxt] = frames[nxt], frames[self._cur_frame_idx]
        self._rebuild_frame_list(nxt)

    def _toggle_play(self):
        if self._playing:
            self._stop_play()
        else:
            self._playing = True
            self._play_started_at = time.monotonic()
            self.play_btn.setText("⏹ Stop Preview")
            self._play_timer.start(65)
            self._on_play_tick()

    def _stop_play(self):
        if not self._playing:
            return
        self._playing = False
        self._play_timer.stop()
        self.play_btn.setText("▶ Play Preview")
        self.canvas.set_preview_frame(False)

    def stop_preview(self):
        """Stop preview playback when switching tabs or closing window."""
        self._stop_play()

    def _on_play_tick(self):
        if not self._playing:
            return
        elapsed = time.monotonic() - self._play_started_at
        frame_map = compute_user_animation_frame(self._current_anim, elapsed)
        self.canvas.set_preview_frame(True, frame_map)
        if self.live_chk.isChecked():
            self.live_preview_frame.emit(frame_map)

    def _persist_current_anim(self) -> Dict:
        self._on_meta_edited()
        clean = sanitize_animation(self._current_anim)
        clean["frames"] = [
            {"duration_ms": f["duration_ms"], "per_key": sanitize_per_key(f["per_key"])}
            for f in clean["frames"]
        ]
        self._current_anim = clean
        replaced = False
        for i, existing in enumerate(self._animations):
            if existing["id"] == clean["id"]:
                self._animations[i] = json.loads(json.dumps(clean))
                replaced = True
                break
        if not replaced:
            self._animations.append(json.loads(json.dumps(clean)))
        self._save_animations(self._animations)
        self._refresh_anim_combo()
        self.animations_changed.emit()
        return clean

    def _on_new_anim(self):
        self._stop_play()
        idx = len(self._animations) + 1
        self._load_anim_into_ui(self._make_blank_animation(f"Custom Anim {idx}"), select_frame=0)

    def _on_save_anim(self):
        saved = self._persist_current_anim()
        QMessageBox.information(self, "Animation Saved", f"Saved '{saved['name']}' ({len(saved['frames'])} frames).")

    def _on_delete_anim(self):
        self._stop_play()
        cur_id = self._current_anim.get("id")
        before = len(self._animations)
        self._animations = [a for a in self._animations if a["id"] != cur_id]
        if len(self._animations) < before:
            self._save_animations(self._animations)
            self.animations_changed.emit()
        next_anim = (
            json.loads(json.dumps(self._animations[0]))
            if self._animations
            else self._make_blank_animation()
        )
        self._load_anim_into_ui(next_anim, select_frame=0)

    def _on_use_in_studio(self):
        self._stop_play()
        saved = self._persist_current_anim()
        self.use_animation_requested.emit(f"user:{saved['id']}")

    def _on_export_anim(self):
        self._on_meta_edited()
        slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in self._current_anim["name"]).strip("_") or "animation"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export RK61 Animation",
            f"{slug}.rk61anim.json",
            "RK61 Animation (*.rk61anim.json *.json)",
        )
        if not path:
            return
        try:
            payload = build_animation_export_payload(self._current_anim)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            QMessageBox.information(self, "Animation Exported", f"Exported animation to:\n{path}")
        except Exception as e:
            QMessageBox.warning(self, "Export Failed", str(e))

    def _on_import_anim(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import RK61 Animation",
            "",
            "RK61 Animation (*.rk61anim.json *.json)",
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            anim = parse_animation_import_payload(data)
            # Avoid silently overwriting an unrelated animation if IDs collide
            if any(a["id"] == anim["id"] for a in self._animations):
                anim["id"] = make_animation_id()
            self._stop_play()
            self._load_anim_into_ui(anim, select_frame=0)
            self._persist_current_anim()
            QMessageBox.information(self, "Animation Imported", f"Imported '{anim['name']}' ({len(anim['frames'])} frames).")
        except Exception as e:
            QMessageBox.warning(self, "Import Failed", str(e))
