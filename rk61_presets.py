#!/usr/bin/env python3
"""
RK61 RGB Studio - Color Mode Export/Import & User Animation Schema/Playback Helpers
"""

import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

from rk61_hid import RK61_KEYS, RK61_MODES, parse_hex_color, rgb_to_hex

VALID_KEY_IDS = {str(b_idx) for _, b_idx, *_ in RK61_KEYS}
VALID_MODE_BITS = {m_bit for m_bit, _ in RK61_MODES}
_HEX_RE = re.compile(r"^#?[0-9a-fA-F]{6}$")


def normalize_hex_color(value: Any, fallback: str = "#FF003C") -> str:
    """Normalize a color string to '#RRGGBB', or return fallback if invalid."""
    if isinstance(value, str):
        s = value.strip()
        if _HEX_RE.match(s):
            return "#" + s.lstrip("#").upper()
    return fallback


def sanitize_per_key(raw_map: Any, keep_black: bool = False) -> Dict[str, str]:
    """Validate and normalize a per-key bIndex -> '#RRGGBB' dictionary."""
    if not isinstance(raw_map, dict):
        return {}
    out: Dict[str, str] = {}
    for k, v in raw_map.items():
        ks = str(k).strip()
        if ks not in VALID_KEY_IDS:
            continue
        hx = normalize_hex_color(v, fallback="")
        if not hx:
            continue
        if not keep_black and hx == "#000000":
            continue
        out[ks] = hx
    return out


def _clamp_int(val: Any, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(val)))
    except (TypeError, ValueError):
        return default


def sanitize_mode_state(raw: Any) -> Dict[str, Any]:
    """Sanitize a full RK61 color mode configuration dictionary."""
    src = raw if isinstance(raw, dict) else {}
    try:
        mode_bit = int(src.get("mode_bit", 17))
    except (TypeError, ValueError):
        mode_bit = 17
    if mode_bit not in VALID_MODE_BITS:
        mode_bit = 17
    return {
        "mode_bit": mode_bit,
        "color": normalize_hex_color(src.get("color"), "#FF003C"),
        "random_colors": bool(src.get("random_colors", False)),
        "brightness": _clamp_int(src.get("brightness", 5), 0, 5, 5),
        "speed": _clamp_int(src.get("speed", 3), 1, 5, 3),
        "sleep": _clamp_int(src.get("sleep", 5), 1, 5, 5),
        "per_key": sanitize_per_key(src.get("per_key", {})),
        "music_mode": str(src.get("music_mode", "off") or "off"),
        "sw_anim_mode": str(src.get("sw_anim_mode", "off") or "off"),
        "palette": str(src.get("palette", "rog") or "rog"),
        "gain": _clamp_int(src.get("gain", 10), 2, 30, 10),
        "flow": _clamp_int(src.get("flow", 6), 1, 10, 6),
        "sw_speed": _clamp_int(src.get("sw_speed", 80), 0, 200, 80),
    }


def make_animation_id() -> str:
    """Generate a short unique identifier for a user animation."""
    return uuid.uuid4().hex[:10]


def sanitize_animation(raw: Any, default_name: str = "Custom Animation") -> Dict[str, Any]:
    """Validate and normalize a keyframe animation definition."""
    src = raw if isinstance(raw, dict) else {}
    anim_id = str(src.get("id") or "").strip() or make_animation_id()
    name = str(src.get("name") or default_name).strip()[:60] or default_name
    loop_mode = str(src.get("loop_mode", "loop")).strip().lower()
    if loop_mode not in ("loop", "ping_pong"):
        loop_mode = "loop"
    transition = str(src.get("transition", "smooth")).strip().lower()
    if transition not in ("step", "smooth"):
        transition = "smooth"

    raw_frames = src.get("frames")
    frames: List[Dict[str, Any]] = []
    if isinstance(raw_frames, list):
        for fr in raw_frames[:240]:
            if not isinstance(fr, dict):
                continue
            dur = _clamp_int(fr.get("duration_ms", 250), 50, 10000, 250)
            pk = sanitize_per_key(fr.get("per_key", {}))
            frames.append({"duration_ms": dur, "per_key": pk})

    if not frames:
        frames.append({"duration_ms": 250, "per_key": {}})

    return {
        "id": anim_id,
        "name": name,
        "loop_mode": loop_mode,
        "transition": transition,
        "frames": frames,
    }


def build_mode_export_payload(
    name: str,
    state: Dict[str, Any],
    custom_animation: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build a portable JSON payload for exporting a color mode or preset."""
    payload: Dict[str, Any] = {
        "format": "rk61_rgb_mode",
        "version": 1,
        "name": str(name or "RK61 Color Mode").strip()[:60] or "RK61 Color Mode",
        "mode": sanitize_mode_state(state),
    }
    if custom_animation is not None:
        payload["custom_animation"] = sanitize_animation(custom_animation)
    return payload


def parse_mode_import_payload(data: Any) -> Tuple[str, Dict[str, Any], Optional[Dict[str, Any]]]:
    """Parse and validate an imported color mode JSON object."""
    if not isinstance(data, dict):
        raise ValueError("JSON root must be an object.")

    if data.get("format") == "rk61_rgb_mode" and isinstance(data.get("mode"), dict):
        name = str(data.get("name") or "Imported Mode").strip()[:60] or "Imported Mode"
        mode = sanitize_mode_state(data["mode"])
        custom_anim = None
        if isinstance(data.get("custom_animation"), dict):
            custom_anim = sanitize_animation(data["custom_animation"])
        return name, mode, custom_anim

    # Fallback: accept plain mode state dict (e.g. from config.json)
    if any(k in data for k in ("mode_bit", "per_key", "color", "music_mode", "sw_anim_mode")):
        name = str(data.get("name") or "Imported Mode").strip()[:60] or "Imported Mode"
        return name, sanitize_mode_state(data), None

    raise ValueError("File is not a recognized RK61 color mode export.")


def build_animation_export_payload(anim: Dict[str, Any]) -> Dict[str, Any]:
    """Build a portable JSON payload for exporting a custom animation."""
    clean = sanitize_animation(anim)
    return {
        "format": "rk61_rgb_animation",
        "version": 1,
        "animation": clean,
    }


def parse_animation_import_payload(data: Any) -> Dict[str, Any]:
    """Parse and validate an imported custom animation JSON object."""
    if not isinstance(data, dict):
        raise ValueError("JSON root must be an object.")

    if data.get("format") == "rk61_rgb_animation" and isinstance(data.get("animation"), dict):
        return sanitize_animation(data["animation"])
    if isinstance(data.get("frames"), list):
        return sanitize_animation(data)
    raise ValueError("File is not a recognized RK61 animation export.")


def _frame_to_full_map(per_key: Dict[str, str]) -> Dict[str, str]:
    return {k: per_key.get(k, "#000000") for k in VALID_KEY_IDS}


def compute_user_animation_frame(anim: Dict[str, Any], elapsed_sec: float) -> Dict[str, str]:
    """Evaluate a user keyframe animation at `elapsed_sec`, returning all 61 key colors."""
    frames = anim.get("frames") or []
    if not frames:
        return {k: "#000000" for k in VALID_KEY_IDS}
    if len(frames) == 1:
        return _frame_to_full_map(frames[0].get("per_key", {}))

    loop_mode = anim.get("loop_mode", "loop")
    transition = anim.get("transition", "smooth")

    # Build ordered frame playback sequence
    if loop_mode == "ping_pong" and len(frames) >= 3:
        seq = list(frames) + list(reversed(frames[1:-1]))
    elif loop_mode == "ping_pong":
        seq = list(frames)
    else:
        seq = list(frames)

    durations = [max(0.05, float(fr.get("duration_ms", 250)) / 1000.0) for fr in seq]
    total_dur = sum(durations)
    if total_dur <= 0.0:
        return _frame_to_full_map(seq[0].get("per_key", {}))

    pos = elapsed_sec % total_dur
    cur_idx = 0
    acc = 0.0
    for i, dur in enumerate(durations):
        if pos < acc + dur or i == len(seq) - 1:
            cur_idx = i
            break
        acc += dur

    cur_frame = seq[cur_idx].get("per_key", {})
    if transition != "smooth":
        return _frame_to_full_map(cur_frame)

    next_idx = (cur_idx + 1) % len(seq)
    next_frame = seq[next_idx].get("per_key", {})
    t = max(0.0, min(1.0, (pos - acc) / durations[cur_idx]))

    out: Dict[str, str] = {}
    for k in VALID_KEY_IDS:
        hx1 = cur_frame.get(k, "#000000")
        hx2 = next_frame.get(k, "#000000")
        if hx1 == hx2:
            out[k] = hx1
            continue
        r1, g1, b1 = parse_hex_color(hx1) if hx1 != "#000000" else (0, 0, 0)
        r2, g2, b2 = parse_hex_color(hx2) if hx2 != "#000000" else (0, 0, 0)
        out[k] = rgb_to_hex((
            int(r1 + (r2 - r1) * t),
            int(g1 + (g2 - g1) * t),
            int(b1 + (b2 - b1) * t),
        ))
    return out
