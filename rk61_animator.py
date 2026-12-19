#!/usr/bin/env python3
"""
RK61 RGB Studio - Audio-Reactive Spectrum & Software RGB Animation Engine
- Cross-platform audio loopback capture (PipeWire `parec` on Linux, WASAPI loopback via `soundcard` on Windows)
- 512-point Hann FFT 14-band analyzer & spectral-flux BeatOnsetTracker
- 70+ per-key 61-key music reactive, screen ambilight & custom software animations for RK61 (258A:00E1)
"""

import array
import base64
import colorsys
import json
import math
import os
import sys
import random
import subprocess
import time
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import QThread, Signal

from rk61_hid import parse_hex_color, rgb_to_hex, RK61_KEYS


SAMPLE_RATE = 22050
CHUNK_SAMPLES = 256
CHUNK_BYTES = CHUNK_SAMPLES * 2  # s16le mono (~11.6 ms per read)
WIN_SAMPLES = 512  # 23.2 ms 512-pt radix-2 FFT window (43 Hz bin resolution, 2x overlap)
BAND_FREQS = [60, 100, 160, 240, 360, 520, 760, 1100, 1600, 2300, 3300, 4600, 6400, 8800]
BAND_WEIGHTS = [1.0 + (i ** 1.15) * 0.28 for i in range(len(BAND_FREQS))]

# Continuous contiguous FFT bin ranges [start, end) across 43..10500 Hz (zero frequency blind spots)
_BAND_BINS: List[Tuple[int, int]] = [
    (1, 3),      # 43 - 129 Hz (sub-bass)
    (2, 4),      # 86 - 172 Hz (bass punch)
    (4, 6),      # 172 - 258 Hz (low)
    (5, 8),      # 215 - 344 Hz (warmth)
    (8, 11),     # 344 - 473 Hz (low-mid)
    (11, 16),    # 473 - 689 Hz (mid)
    (16, 22),    # 689 - 947 Hz (vocals)
    (22, 31),    # 947 - 1.33 kHz (upper mid)
    (31, 44),    # 1.33 - 1.89 kHz (presence)
    (44, 62),    # 1.89 - 2.67 kHz (clarity)
    (62, 87),    # 2.67 - 3.75 kHz (treble 1)
    (87, 124),   # 3.75 - 5.34 kHz (treble 2)
    (124, 175),  # 5.34 - 7.53 kHz (brilliance)
    (175, 245),  # 7.53 - 10.55 kHz (air/hi-hat)
]

# Precompute 512-point Hann window and radix-2 Cooley-Tukey FFT tables
_WIN_N = WIN_SAMPLES
_FFT_BITS = _WIN_N.bit_length() - 1
_FFT_HANN = [0.5 * (1.0 - math.cos(2.0 * math.pi * i / (_WIN_N - 1))) for i in range(_WIN_N)]
_FFT_REV = [int(f"{i:0{_FFT_BITS}b}"[::-1], 2) for i in range(_WIN_N)]
_FFT_STAGES = []
_m = 2
while _m <= _WIN_N:
    _half = _m // 2
    _FFT_STAGES.append((
        _m,
        _half,
        [math.cos(-2.0 * math.pi * k / _m) for k in range(_half)],
        [math.sin(-2.0 * math.pi * k / _m) for k in range(_half)],
    ))
    _m <<= 1

# Precompute RK61 key grid coordinates:
#   _RK61_KEY_META: (bIndex, col 0..13, row_from_bottom 0..4, aspect_dist)
#   _RK61_KEY_GEOM: (bIndex, kx [-1.49..1.49], ky [-0.50..0.50], r_phys, theta)
_RK61_KEY_META: List[Tuple[int, int, int, float]] = []
_RK61_KEY_GEOM: List[Tuple[int, float, float, float, float]] = []
for _lbl, _bidx, _x1, _y1, _x2, _y2 in RK61_KEYS:
    cx = ((_x1 + _x2) * 0.5) / 708.0
    cy = ((_y1 + _y2) * 0.5) / 238.0
    col = max(0, min(13, int(cx * 14.0)))
    # Row 4 = bottom (spacebar), Row 0 = top (numbers) -> invert so 0 is bottom bar base
    row_from_bottom = max(0, min(4, 4 - int(cy * 5.0)))
    dist = math.hypot(cx - 0.5, (cy - 0.5) * 1.4)
    _RK61_KEY_META.append((_bidx, col, row_from_bottom, dist))

    kx = (cx - 0.5) * 2.975  # Proportional physical aspect (~708/238)
    ky = cy - 0.5
    _RK61_KEY_GEOM.append((_bidx, kx, ky, math.hypot(kx, ky), math.atan2(ky, kx)))


def analyze_pcm_window(float_samples: List[float]) -> Tuple[List[float], float]:
    """Computes continuous 14-band spectral magnitudes and RMS via 512-pt Hann FFT."""
    n = len(float_samples)
    if n < 64:
        return [0.0] * 14, 0.0

    if n >= _WIN_N:
        buf = float_samples[-_WIN_N:]
    else:
        buf = [0.0] * (_WIN_N - n) + float_samples

    # Windowed signal for true RMS and bit-reversed FFT input
    win_sq = 0.0
    for i in range(_WIN_N):
        w = buf[i] * _FFT_HANN[i]
        win_sq += w * w
    rms = math.sqrt(win_sq / float(_WIN_N))

    re = [buf[_FFT_REV[i]] * _FFT_HANN[_FFT_REV[i]] for i in range(_WIN_N)]
    im = [0.0] * _WIN_N
    for m, half, wr_tbl, wi_tbl in _FFT_STAGES:
        for start in range(0, _WIN_N, m):
            for k in range(half):
                i1 = start + k
                i2 = i1 + half
                wr = wr_tbl[k]
                wi = wi_tbl[k]
                r2 = re[i2]
                im2 = im[i2]
                tr = wr * r2 - wi * im2
                ti = wr * im2 + wi * r2
                re[i2] = re[i1] - tr
                im[i2] = im[i1] - ti
                re[i1] += tr
                im[i1] += ti

    inv_scale = 1.0 / (_WIN_N * 0.25)
    mags = [math.hypot(re[k], im[k]) * inv_scale for k in range(_WIN_N // 2)]

    bands: List[float] = []
    for b_start, b_end in _BAND_BINS:
        sub = mags[b_start:b_end]
        peak_mag = max(sub) if sub else 0.0
        rms_mag = math.sqrt(sum(v * v for v in sub) / max(1, len(sub))) if sub else 0.0
        bands.append(peak_mag * 0.60 + rms_mag * 0.40)
    return bands, rms


def analyze_pcm_chunk(pcm_bytes: bytes) -> Tuple[List[float], float]:
    """Computes raw 14-band spectral magnitudes and RMS from s16le mono PCM bytes."""
    samples = array.array("h")
    samples.frombytes(pcm_bytes[: (len(pcm_bytes) // 2) * 2])
    if len(samples) < 256:
        return [0.0] * 14, 0.0
    n = min(_WIN_N, len(samples))
    return analyze_pcm_window([samples[i] / 32768.0 for i in range(n)])


_BEAT_FLUX_W = (1.6, 1.6, 1.5, 1.2, 1.15, 1.1, 1.1, 1.0, 0.8, 0.7, 0.65, 0.6, 0.55, 0.4)


class BeatOnsetTracker:
    """Spectral-flux + sub-bass onset detector with adaptive threshold and 150 ms beat lock."""

    def __init__(self):
        self._prev_bands: List[float] = [0.0] * 14
        self._slow_bass: float = 0.0
        self._mean_score: float = 0.04
        self._prev_score: float = 0.0
        self._last_beat_t: float = 0.0
        self._env: float = 0.0

    def update(self, norm_bands: List[float], now: Optional[float] = None) -> float:
        t_now = time.monotonic() if now is None else now
        flux = 0.0
        for i in range(min(14, len(norm_bands))):
            diff = norm_bands[i] - self._prev_bands[i]
            if diff > 0.0:
                flux += diff * _BEAT_FLUX_W[i]
            self._prev_bands[i] = norm_bands[i]

        bass_now = (norm_bands[0] + norm_bands[1] + norm_bands[2]) / 3.0 if len(norm_bands) >= 3 else 0.0
        self._slow_bass = self._slow_bass * 0.90 + bass_now * 0.10
        bass_jump = max(0.0, bass_now - self._slow_bass)

        score = flux * 0.35 + bass_jump * 1.55
        thresh = max(0.11, self._mean_score * 1.55 + 0.06)
        self._mean_score = self._mean_score * 0.89 + score * 0.11

        self._env *= 0.80
        if score > thresh and score > self._prev_score and (t_now - self._last_beat_t) >= 0.15:
            self._last_beat_t = t_now
            self._env = max(self._env, min(1.0, 0.58 + score * 0.85))
        self._prev_score = score
        return self._env


class AudioSpectrumWorker(QThread):
    """Streams default PipeWire sink monitor via parec and emits smoothed 14-band spectrum."""

    spectrum_ready = Signal(list, float, float)  # (bands_14, rms, beat_strength)
    error_signal = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._running = True
        self._proc: Optional[subprocess.Popen] = None

    def stop(self):
        self._running = False
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.0)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
        self.wait(1500)

    def _process_norm_dsp(self, ring, beat_tracker, smooth_bands, smooth_rms, agc_peak):
        raw_bands, raw_rms = analyze_pcm_window(ring)
        weighted_bands = [raw_bands[i] * BAND_WEIGHTS[i] for i in range(14)]
        frame_peak = max(weighted_bands) if weighted_bands else 0.0
        if frame_peak > agc_peak:
            agc_peak = agc_peak * 0.88 + frame_peak * 0.12
        else:
            agc_peak = max(0.08, agc_peak * 0.994)

        norm_bands: List[float] = []
        denom = max(0.06, agc_peak)
        for w_val in weighted_bands:
            if w_val < 0.008:
                norm_bands.append(0.0)
                continue
            ratio = max(0.0, w_val / denom)
            norm = min(1.0, ratio ** 0.68)
            norm_bands.append(0.0 if norm < 0.04 else norm)

        spatial_bands = [0.0] * 14
        for i in range(14):
            if i == 0:
                spatial_bands[i] = norm_bands[0] * 0.78 + norm_bands[1] * 0.22
            elif i == 13:
                spatial_bands[i] = norm_bands[12] * 0.22 + norm_bands[13] * 0.78
            else:
                spatial_bands[i] = (
                    norm_bands[i - 1] * 0.20 + norm_bands[i] * 0.60 + norm_bands[i + 1] * 0.20
                )

        for i in range(14):
            target = spatial_bands[i]
            if target >= smooth_bands[i]:
                smooth_bands[i] = smooth_bands[i] * 0.72 + target * 0.28
            else:
                smooth_bands[i] = smooth_bands[i] * 0.89 + target * 0.11

        beat_env = beat_tracker.update(norm_bands)
        raw_norm_rms = min(1.0, (raw_rms * 3.1) / max(0.12, agc_peak * 1.3))
        if raw_norm_rms < 0.02:
            raw_norm_rms = 0.0
        if raw_norm_rms >= smooth_rms:
            smooth_rms = smooth_rms * 0.68 + raw_norm_rms * 0.32
        else:
            smooth_rms = smooth_rms * 0.88 + raw_norm_rms * 0.12

        self.spectrum_ready.emit(list(smooth_bands), smooth_rms, beat_env)
        return smooth_rms, agc_peak

    def _run_windows_loopback(self):
        try:
            import soundcard as sc  # type: ignore
        except Exception as e:
            self.error_signal.emit(f"Install 'soundcard' package for Windows loopback audio ({e})")
            return

        smooth_bands = [0.0] * 14
        smooth_rms = 0.0
        agc_peak = 0.12
        beat_tracker = BeatOnsetTracker()
        ring = [0.0] * WIN_SAMPLES
        tick = 0

        try:
            spk = sc.default_speaker()
            mic = sc.get_microphone(id=str(spk.name), include_loopback=True)
            with mic.recorder(samplerate=SAMPLE_RATE, channels=1, blocksize=CHUNK_SAMPLES) as rec:
                while self._running:
                    data = rec.record(numframes=CHUNK_SAMPLES)
                    samples = [float(x[0]) if hasattr(x, "__len__") else float(x) for x in data]
                    if len(samples) < CHUNK_SAMPLES:
                        samples.extend([0.0] * (CHUNK_SAMPLES - len(samples)))
                    ring = ring[CHUNK_SAMPLES:] + samples[:CHUNK_SAMPLES]
                    tick += 1
                    if tick % 2 != 0:
                        continue
                    smooth_rms, agc_peak = self._process_norm_dsp(
                        ring, beat_tracker, smooth_bands, smooth_rms, agc_peak
                    )
        except Exception as e:
            if self._running:
                self.error_signal.emit(f"Windows WASAPI capture failed: {e}")

    def run(self):
        if sys.platform.startswith("win"):
            self._run_windows_loopback()
            return

        cmd = [
            "parec",
            "--device=@DEFAULT_MONITOR@",
            "--latency-msec=18",
            "--raw",
            "--format=s16le",
            f"--rate={SAMPLE_RATE}",
            "--channels=1",
        ]
        smooth_bands = [0.0] * 14
        smooth_rms = 0.0
        agc_peak = 0.12
        beat_tracker = BeatOnsetTracker()
        ring = [0.0] * WIN_SAMPLES
        tick = 0

        try:
            while self._running:
                if self._proc is None or self._proc.poll() is not None:
                    try:
                        self._proc = subprocess.Popen(
                            cmd,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                        )
                    except Exception as e:
                        self.error_signal.emit(f"Audio capture failed to start: {e}")
                        return

                while self._running and self._proc and self._proc.stdout:
                    raw = self._proc.stdout.read(CHUNK_BYTES)
                    if not raw:
                        break
                    if len(raw) < CHUNK_BYTES:
                        continue

                    chunk_arr = array.array("h")
                    chunk_arr.frombytes(raw[:CHUNK_BYTES])
                    # Slide 512-sample ring buffer cleanly with latest 256 samples (~11.6ms)
                    ring = ring[CHUNK_SAMPLES:] + [s / 32768.0 for s in chunk_arr]

                    tick += 1
                    # Analyze & emit every 2nd chunk (~43 Hz) using full 23.2ms Hann FFT window
                    if tick % 2 != 0:
                        continue

                    raw_bands, raw_rms = analyze_pcm_window(ring)
                    weighted_bands = [raw_bands[i] * BAND_WEIGHTS[i] for i in range(14)]

                    # Musical slow-breathing AGC computed on weighted bands so loud bass doesn't crush mids/treble
                    frame_peak = max(weighted_bands) if weighted_bands else 0.0
                    if frame_peak > agc_peak:
                        agc_peak = agc_peak * 0.88 + frame_peak * 0.12
                    else:
                        agc_peak = max(0.08, agc_peak * 0.994)

                    # Normalize + perceptual gamma + noise gate
                    norm_bands: List[float] = []
                    denom = max(0.06, agc_peak)
                    for w_val in weighted_bands:
                        if w_val < 0.008:
                            norm_bands.append(0.0)
                            continue
                        ratio = max(0.0, w_val / denom)
                        norm = min(1.0, ratio ** 0.68)
                        norm_bands.append(0.0 if norm < 0.04 else norm)

                    # 3-tap spatial smoothing across neighboring frequency bands for liquid wave cohesion
                    spatial_bands = [0.0] * 14
                    for i in range(14):
                        if i == 0:
                            spatial_bands[i] = norm_bands[0] * 0.78 + norm_bands[1] * 0.22
                        elif i == 13:
                            spatial_bands[i] = norm_bands[12] * 0.22 + norm_bands[13] * 0.78
                        else:
                            spatial_bands[i] = (
                                norm_bands[i - 1] * 0.20
                                + norm_bands[i] * 0.60
                                + norm_bands[i + 1] * 0.20
                            )

                    # Calm, musical attack/decay envelope (no sudden single-frame strobe spikes)
                    for i in range(14):
                        target = spatial_bands[i]
                        if target >= smooth_bands[i]:
                            smooth_bands[i] = smooth_bands[i] * 0.72 + target * 0.28
                        else:
                            smooth_bands[i] = smooth_bands[i] * 0.89 + target * 0.11

                    # Rhythm-game spectral-flux + sub-bass beat onset detection
                    beat_env = beat_tracker.update(norm_bands)

                    raw_norm_rms = min(1.0, (raw_rms * 3.1) / max(0.12, agc_peak * 1.3))
                    if raw_norm_rms < 0.02:
                        raw_norm_rms = 0.0
                    if raw_norm_rms >= smooth_rms:
                        smooth_rms = smooth_rms * 0.68 + raw_norm_rms * 0.32
                    else:
                        smooth_rms = smooth_rms * 0.88 + raw_norm_rms * 0.12

                    self.spectrum_ready.emit(list(smooth_bands), smooth_rms, beat_env)

                if self._running:
                    if self._proc and self._proc.poll() is None:
                        try:
                            self._proc.terminate()
                        except Exception:
                            pass
                    self._proc = None
                    time.sleep(0.5)
        except Exception as e:
            if self._running:
                self.error_signal.emit(str(e))
        finally:
            if self._proc and self._proc.poll() is None:
                try:
                    self._proc.terminate()
                except Exception:
                    pass


def _hsv_rgb(h: float, s: float = 1.0, v: float = 1.0) -> Tuple[int, int, int]:
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, max(0.0, min(1.0, s)), max(0.0, min(1.0, v)))
    return int(r * 255), int(g * 255), int(b * 255)


def _lerp_rgb(c1: Tuple[int, int, int], c2: Tuple[int, int, int], t: float) -> Tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(c1[0] * (1.0 - t) + c2[0] * t),
        int(c1[1] * (1.0 - t) + c2[1] * t),
        int(c1[2] * (1.0 - t) + c2[2] * t),
    )


def _seg_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    len2 = dx * dx + dy * dy
    if len2 <= 1e-8:
        return math.hypot(px - x1, py - y1)
    u = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / len2))
    return math.hypot(px - (x1 + u * dx), py - (y1 + u * dy))


def _palette_color(
    palette: str,
    t: float,
    primary: Tuple[int, int, int],
    freq_levels: Optional[Tuple[float, float, float]] = None,
) -> Tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    if palette == "rog":
        # Rich ROG Cyan -> Deep Cobalt -> Hot Crimson -> Deep Amber (avoids washed-out gray midpoints)
        if t < 0.35:
            return _lerp_rgb((0, 195, 255), (55, 25, 255), t / 0.35)
        if t < 0.72:
            return _lerp_rgb((55, 25, 255), (255, 0, 50), (t - 0.35) / 0.37)
        return _lerp_rgb((255, 0, 50), (255, 85, 0), (t - 0.72) / 0.28)
    if palette == "cyber":
        if t < 0.5:
            return _lerp_rgb((0, 225, 255), (65, 20, 255), t * 2.0)
        return _lerp_rgb((65, 20, 255), (245, 0, 210), (t - 0.5) * 2.0)
    if palette == "sunset":
        if t < 0.4:
            return _lerp_rgb((255, 0, 45), (255, 75, 0), t / 0.4)
        if t < 0.75:
            return _lerp_rgb((255, 75, 0), (255, 175, 0), (t - 0.4) / 0.35)
        return _lerp_rgb((255, 175, 0), (230, 0, 170), (t - 0.75) / 0.25)
    if palette == "emerald":
        if t < 0.5:
            return _lerp_rgb((0, 255, 95), (0, 200, 255), t * 2.0)
        return _lerp_rgb((0, 200, 255), (45, 50, 255), (t - 0.5) * 2.0)
    if palette == "freq_fire_ice":
        # Bass=Crimson, Mid=Gold, Treble=Ice Cyan
        if t < 0.5:
            return _lerp_rgb((255, 0, 35), (255, 195, 0), t * 2.0)
        return _lerp_rgb((255, 195, 0), (0, 230, 255), (t - 0.5) * 2.0)
    if palette == "freq_synth":
        # Bass=Deep Violet, Mid=Acid Mint, Treble=Sky Blue
        if t < 0.5:
            return _lerp_rgb((190, 0, 255), (0, 255, 130), t * 2.0)
        return _lerp_rgb((0, 255, 130), (0, 195, 255), (t - 0.5) * 2.0)
    if palette == "vaporwave":
        if t < 0.5:
            return _lerp_rgb((255, 20, 150), (150, 65, 255), t * 2.0)
        return _lerp_rgb((150, 65, 255), (0, 245, 215), (t - 0.5) * 2.0)
    if palette == "lava_inferno":
        if t < 0.55:
            return _lerp_rgb((230, 0, 10), (255, 85, 0), t / 0.55)
        return _lerp_rgb((255, 85, 0), (255, 225, 65), (t - 0.55) / 0.45)
    if palette == "freq_live":
        # Live Bass=Red, Mid=Green, Treble=Cyan dynamically mixed from current spectrum + position t
        b_e, m_e, h_e = freq_levels if freq_levels is not None else (0.5, 0.5, 0.5)
        w_b = (b_e ** 1.35) * (1.2 - 0.7 * t) + 0.05
        w_m = (m_e ** 1.35) * (1.1 - 0.6 * abs(t - 0.5) * 2.0) + 0.05
        w_h = (h_e ** 1.35) * (0.5 + 0.8 * t) + 0.05
        r_v = w_b * 255.0 + w_m * 20.0
        g_v = w_m * 255.0 + w_h * 195.0
        b_v = w_h * 255.0 + w_b * 35.0
        peak_c = max(1.0, r_v, g_v, b_v)
        scale_c = 255.0 / peak_c
        return (int(r_v * scale_c), int(g_v * scale_c), int(b_v * scale_c))
    if palette == "pastel":
        return _hsv_rgb(0.55 + t * 0.35, 0.55, 1.0)
    if palette == "mono":
        return primary
    # spectrum: full saturated 360-degree rainbow cycle
    return _hsv_rgb(t % 1.0, 1.0, 1.0)


def compute_rk61_music_frame(
    style: str,
    bands: List[float],
    rms: float,
    beat: float,
    phase: float,
    primary_hex: str = "#FF003C",
    palette: str = "rog",
    beat_idx: int = 0,
) -> Dict[str, str]:
    """Generates a 61-key per-key RGB map where motion, poses, and sweeps follow beats."""
    b = bands if len(bands) >= 14 else [0.0] * 14
    pc = parse_hex_color(primary_hex)
    per_key: Dict[str, str] = {}
    freq_levels = (
        sum(b[0:4]) / 4.0,
        sum(b[4:9]) / 5.0,
        sum(b[9:14]) / 5.0,
    )

    def _pal(t: float) -> Tuple[int, int, int]:
        return _palette_color(palette, t, pc, freq_levels) if palette != "mono" else pc

    def _blackout() -> Dict[str, str]:
        for b_idx, *_ in _RK61_KEY_META:
            per_key[str(b_idx)] = "#000000"
        return per_key

    # Instantaneous beat punch emphasized cleanly (low resting baseline, sharp flare on hit)
    beat_p = max(0.0, min(1.0, beat))
    bass = (b[0] + b[1] + b[2]) / 3.0
    mids = (b[4] + b[5] + b[6] + b[7]) / 4.0
    high = max(b[9], b[10], b[11], b[12], b[13])
    silent = max(rms, max(b) * 0.6) < 0.015

    if style == "music_aurora":
        if silent:
            return _blackout()
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            # Crest height & horizontal surge move directly on beat phase + column band energy
            crest_y = 0.6 + min(3.4, (b[col] * 2.4 + beat_p * 1.9)) * (0.5 + 0.5 * math.sin(col * 0.55 - phase * 1.25))
            d_crest = abs(row_b - crest_y)
            glow = max(0.0, 1.0 - d_crest / 1.85)
            if glow < 0.08:
                per_key[str(b_idx)] = "#000000"
                continue
            lvl = min(1.0, glow * (0.28 + 0.42 * rms + 0.55 * beat_p))
            rc = _pal((col / 13.0 - phase * 0.16 + beat_idx * 0.07) % 1.0)
            per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * lvl), int(rc[1] * lvl), int(rc[2] * lvl)))
        return per_key

    if style == "music_eq":
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            band_v = min(1.0, b[col] * 0.92 + beat_p * 0.18)
            if band_v < 0.04:
                per_key[str(b_idx)] = "#000000"
                continue
            lvl = band_v * 5.0
            rc = _pal((row_b / 4.0 + beat_idx * 0.04) % 1.0)
            if lvl >= row_b + 0.72:
                per_key[str(b_idx)] = rgb_to_hex(rc)
            elif lvl > row_b:
                frac = max(0.14, min(1.0, (lvl - row_b) / 0.72))
                per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * frac), int(rc[1] * frac), int(rc[2] * frac)))
            else:
                per_key[str(b_idx)] = "#000000"
        return per_key

    if style == "music_eq_mirror":
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            dist_col = abs(col - 6.5) / 6.5
            band_idx = min(13, int(dist_col * 13.0))
            band_v = min(1.0, b[band_idx] * 0.92 + beat_p * 0.20)
            if band_v < 0.04:
                per_key[str(b_idx)] = "#000000"
                continue
            lvl = band_v * 5.0
            rc = _pal((1.0 - dist_col + beat_idx * 0.05) % 1.0)
            if lvl >= row_b + 0.72:
                per_key[str(b_idx)] = rgb_to_hex(rc)
            elif lvl > row_b:
                frac = max(0.14, min(1.0, (lvl - row_b) / 0.72))
                per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * frac), int(rc[1] * frac), int(rc[2] * frac)))
            else:
                per_key[str(b_idx)] = "#000000"
        return per_key

    if style == "music_wave_horz":
        row_bands = [
            (b[0] + b[1]) * 0.5,
            (b[2] + b[3] + b[4]) / 3.0,
            (b[5] + b[6] + b[7]) / 3.0,
            (b[8] + b[9] + b[10]) / 3.0,
            (b[11] + b[12] + b[13]) / 3.0,
        ]
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            energy = min(1.0, row_bands[row_b] + beat_p * (0.22 if row_b <= 1 else 0.10))
            fill_cols = energy * 14.0
            if energy < 0.06 or col >= fill_cols:
                per_key[str(b_idx)] = "#000000"
            else:
                rc = _pal(col / 13.0)
                fade = min(1.0, max(0.25, fill_cols - col))
                per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * fade), int(rc[1] * fade), int(rc[2] * fade)))
        return per_key

    if style == "music_fire":
        if silent:
            return _blackout()
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            flame_h = bass * 1.65 + mids * 1.05 + b[col] * 0.90 + beat_p * 1.75
            flicker = 0.72 + 0.28 * math.sin(phase * 2.2 + col * 1.1 + row_b * 1.3)
            reach = flame_h * flicker
            if reach <= row_b + 0.10:
                if row_b >= 3 and (high > 0.45 or beat_p > 0.55) and ((col + beat_idx) % 4 == 0):
                    per_key[str(b_idx)] = "#FFCC55"
                else:
                    per_key[str(b_idx)] = "#000000"
            else:
                intensity = max(0.25, min(1.0, (reach - row_b) * 1.15))
                t_col = max(0.0, min(1.0, row_b / 4.0))
                flame_rgb = _lerp_rgb((255, 15, 10), (255, 185, 25), t_col)
                per_key[str(b_idx)] = rgb_to_hex((int(flame_rgb[0] * intensity), int(flame_rgb[1] * intensity), int(flame_rgb[2] * intensity)))
        return per_key

    if style == "music_sparkle":
        if silent:
            return _blackout()
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            if row_b == 0:
                lvl = min(1.0, bass * 0.85 + beat_p * 0.65)
                if lvl < 0.08:
                    per_key[str(b_idx)] = "#000000"
                else:
                    base = _pal((0.88 + beat_idx * 0.11) % 1.0)
                    per_key[str(b_idx)] = rgb_to_hex((int(base[0] * lvl), int(base[1] * lvl), int(base[2] * lvl)))
            else:
                # Spark positions hop ONLY on beat_idx & beat phase (zero idle timer blink)
                bv = b[col]
                spark_gate = 0.5 + 0.5 * math.sin(beat_idx * 2.31 + phase * 1.8 + b_idx * 1.73)
                trigger = min(1.0, bv * 0.70 + high * 0.45 + beat_p * 0.65)
                if trigger > 0.28 and spark_gate > (0.68 - 0.35 * beat_p):
                    spark_c = _pal((col / 13.0 + beat_idx * 0.13) % 1.0)
                    lvl = min(1.0, trigger * spark_gate * 1.35)
                    per_key[str(b_idx)] = rgb_to_hex((int(spark_c[0] * lvl), int(spark_c[1] * lvl), int(spark_c[2] * lvl)))
                else:
                    per_key[str(b_idx)] = "#000000"
        return per_key

    if style == "music_pulse":
        # Beat Shockwave Wall: expands outward from center to edges on every beat hit
        if silent:
            return _blackout()
        reach = 0.08 + min(1.0, bass * 0.38 + rms * 0.28 + beat_p * 0.85) * 1.50
        for b_idx, _kx, _ky, r_phys, _th in _RK61_KEY_GEOM:
            if r_phys <= reach + 0.18:
                wall = max(0.0, 1.0 - abs(r_phys - reach * 0.72) / 0.52)
                lvl = min(1.0, wall * (0.28 + 0.42 * rms + 0.65 * beat_p))
                if lvl < 0.06:
                    per_key[str(b_idx)] = "#000000"
                else:
                    rc = _pal((beat_idx * 0.19 + r_phys * 0.45) % 1.0)
                    per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * lvl), int(rc[1] * lvl), int(rc[2] * lvl)))
            else:
                per_key[str(b_idx)] = "#000000"
        return per_key

    if style == "music_cyber_shift":
        # Kinetic Beat Crossfade Sweep: color front sweeps left <-> right on beats
        if silent:
            return _blackout()
        direction = 1 if (beat_idx % 2 == 0) else -1
        swing = 0.5 + 0.5 * math.sin(phase * 1.45)
        split_col = (swing * 13.0) if direction > 0 else (13.0 - swing * 13.0)
        c_a = _pal((beat_idx * 0.23) % 1.0)
        c_b = _pal((beat_idx * 0.23 + 0.5) % 1.0)
        bright = min(1.0, 0.20 + rms * 0.45 + beat_p * 0.65)
        for b_idx, col, _row_b, _dist in _RK61_KEY_META:
            t_blend = max(0.0, min(1.0, (col - split_col) / 3.5 + 0.5))
            edge = max(0.0, 1.0 - abs(col - split_col) / 2.4)
            col_rgb = _lerp_rgb(c_a, c_b, t_blend)
            lvl = min(1.0, bright * (0.45 + 0.55 * edge + 0.25 * beat_p))
            per_key[str(b_idx)] = rgb_to_hex((int(col_rgb[0] * lvl), int(col_rgb[1] * lvl), int(col_rgb[2] * lvl)))
        return per_key

    if style == "music_rainbow_flow":
        if silent:
            return _blackout()
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            wave_gate = 0.5 + 0.5 * math.sin(col * 0.65 - phase * 1.55 + row_b * 0.45)
            lvl = min(1.0, (0.18 + 0.48 * b[col] + 0.58 * beat_p) * (0.28 + 0.72 * wave_gate))
            if lvl < 0.08:
                per_key[str(b_idx)] = "#000000"
                continue
            hue = (col / 14.0 + row_b * 0.05 - phase * 0.24) % 1.0
            sat = 0.65 if palette == "pastel" else 1.0
            rc = _hsv_rgb(hue, sat, 1.0) if palette in ("spectrum", "pastel") else _pal(hue)
            per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * lvl), int(rc[1] * lvl), int(rc[2] * lvl)))
        return per_key

    if style == "music_bass_zones":
        if silent:
            return _blackout()
        e_bass = min(1.0, ((b[0] + b[1] + b[2] + b[3]) / 4.0) * 1.05 + beat_p * 0.62)
        e_mid = min(1.0, ((b[4] + b[5] + b[6] + b[7] + b[8]) / 5.0) * 1.25 + beat_p * 0.25)
        e_high = min(1.0, ((b[9] + b[10] + b[11] + b[12] + b[13]) / 5.0) * 1.35)
        # Zone centers physically slide inward/outward with bass vs treble punch
        c_l = 0.10 + e_bass * 0.22
        c_r = 0.90 - e_high * 0.22
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            x = col / 13.0
            w_l = max(0.0, 1.0 - abs(x - c_l) * 2.4)
            w_m = max(0.0, 1.0 - abs(x - 0.50) * 2.5)
            w_r = max(0.0, 1.0 - abs(x - c_r) * 2.4)
            lvl = min(1.0, max(w_l * e_bass, w_m * e_mid, w_r * e_high))
            if lvl < 0.08:
                per_key[str(b_idx)] = "#000000"
            else:
                rc = _pal((x + (0.08 if beat_idx % 2 else 0.0) + row_b * 0.04) % 1.0)
                per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * lvl), int(rc[1] * lvl), int(rc[2] * lvl)))
        return per_key

    if style == "music_beat_rings":
        if silent:
            return _blackout()
        energy = min(1.0, rms * 0.55 + beat_p * 0.72)
        for b_idx, _kx, _ky, r_phys, _th in _RK61_KEY_GEOM:
            ring_pos = abs(((r_phys - phase * 0.62) % 0.72) - 0.36)
            ring = max(0.0, 1.0 - ring_pos / 0.145)
            if ring <= 0.04:
                per_key[str(b_idx)] = "#000000"
            else:
                lvl = min(1.0, ring * (0.22 + 0.38 * energy + 0.58 * beat_p))
                rc = _pal((r_phys * 0.85 - phase * 0.16 + beat_idx * 0.09) % 1.0)
                per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * lvl), int(rc[1] * lvl), int(rc[2] * lvl)))
        return per_key

    if style == "music_waterfall":
        if silent:
            return _blackout()
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            sym = abs(col - 6.5) / 6.5
            band_i = min(13, int(sym * 13.0))
            wave = max(0.0, math.sin(sym * 5.2 - phase * 1.95 + row_b * 0.45))
            lvl = min(1.0, (b[band_i] * 0.68 + beat_p * 0.68) * (0.12 + 0.88 * wave))
            if lvl < 0.07:
                per_key[str(b_idx)] = "#000000"
            else:
                rc = _pal((sym * 0.8 + row_b * 0.08 - phase * 0.12) % 1.0)
                per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * lvl), int(rc[1] * lvl), int(rc[2] * lvl)))
        return per_key

    if style == "music_starlight":
        if silent:
            return _blackout()
        ambient = min(0.08, rms * 0.10)
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            # New stars ignite directly on each beat_idx step & treble burst
            star_wave = max(0.0, math.sin(beat_idx * 2.13 + phase * 1.45 + b_idx * 2.17 + col * 0.7)) ** 2.8
            spark = star_wave * min(1.0, b[col] * 0.55 + high * 0.55 + beat_p * 0.82) * 1.35
            lvl = min(1.0, ambient + spark)
            if lvl < 0.06:
                per_key[str(b_idx)] = "#000000"
            else:
                rc = _pal((col / 13.0 + row_b * 0.07 + beat_idx * 0.11) % 1.0)
                per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * lvl), int(rc[1] * lvl), int(rc[2] * lvl)))
        return per_key

    if style == "music_vu_split":
        if silent:
            return _blackout()
        b_peak = max(b[0], b[1], b[2], b[3])
        t_peak = max(b[8], b[9], b[10], b[11], b[12])
        left_reach = min(7.0, (b_peak * 0.78 + beat_p * 0.55) * 7.0)
        right_reach = min(7.0, (t_peak * 0.85 + beat_p * 0.30) * 7.2)
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            if col <= 6:
                fill = max(0.0, min(1.0, left_reach - col)) if col < left_reach else 0.0
                rc = _pal(0.85 - row_b * 0.06)
            else:
                dist_edge = 13 - col
                fill = max(0.0, min(1.0, right_reach - dist_edge)) if dist_edge < right_reach else 0.0
                rc = _pal(0.12 + row_b * 0.06)
            per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * fill), int(rc[1] * fill), int(rc[2] * fill))) if fill > 0.04 else "#000000"
        return per_key

    if style == "music_helix":
        if silent:
            return _blackout()
        energy = min(1.0, rms * 0.55 + beat_p * 0.72)
        # Amplitude flattens toward center row when calm and whips full height on beats
        amp = 0.20 + 1.95 * energy
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            y1 = 2.0 + amp * math.sin(col * 0.55 - phase * 1.45)
            y2 = 2.0 + amp * math.sin(col * 0.55 - phase * 1.45 + math.pi)
            w1 = max(0.0, 1.0 - abs(row_b - y1) / (0.95 + 0.35 * beat_p))
            w2 = max(0.0, 1.0 - abs(row_b - y2) / (0.95 + 0.35 * beat_p))
            dom_w = max(w1, w2)
            if dom_w < 0.10:
                per_key[str(b_idx)] = "#000000"
            else:
                dominant = _pal((col / 13.0 + beat_idx * 0.08) % 1.0) if w1 >= w2 else _pal((col / 13.0 + 0.5 + beat_idx * 0.08) % 1.0)
                lvl = min(1.0, dom_w * (0.28 + 0.35 * b[col] + 0.55 * beat_p))
                per_key[str(b_idx)] = rgb_to_hex((int(dominant[0] * lvl), int(dominant[1] * lvl), int(dominant[2] * lvl)))
        return per_key

    if style == "music_ball_expand":
        if silent:
            return _blackout()
        energy = min(1.0, (rms ** 1.15) * 0.36 + bass * 0.22 + beat_p * 0.52)
        radius = 0.08 + energy * 1.48
        for b_idx, _kx, _ky, r_phys, _th in _RK61_KEY_GEOM:
            if r_phys <= radius + 0.16:
                edge = max(0.0, min(1.0, (radius + 0.16 - r_phys) / 0.22))
                core = 0.62 + 0.38 * max(0.0, 1.0 - r_phys / max(0.20, radius + 0.12))
                lvl = max(0.0, min(1.0, edge * core * (0.42 + 0.32 * energy + 0.42 * beat_p)))
                rc = _pal((r_phys * 0.65 - phase * 0.12 + beat_idx * 0.08) % 1.0)
                per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * lvl), int(rc[1] * lvl), int(rc[2] * lvl)))
            else:
                per_key[str(b_idx)] = "#000000"
        return per_key

    if style == "music_stickman":
        # Real beat-synced choreographer: snaps between 4 distinct dance poses ON EVERY BEAT!
        if silent:
            return _blackout()
        pose = beat_idx % 4
        snap = min(1.0, beat_p * 1.15)
        if pose == 0:
            # Beat 0: Arms raised V-jump + wide stance
            cx = -0.14 * snap
            bob = -0.06 * snap
            arm_l_y = -0.34 - 0.12 * snap
            arm_r_y = -0.34 - 0.12 * snap
            leg_l_x, leg_r_x = cx - 0.48, cx + 0.48
        elif pose == 1:
            # Beat 1: Disco left punch up, right arm down, lean left
            cx = -0.30 * snap
            bob = 0.03 * (1.0 - snap)
            arm_l_y = -0.38 - 0.10 * snap
            arm_r_y = 0.08
            leg_l_x, leg_r_x = cx - 0.44, cx + 0.28
        elif pose == 2:
            # Beat 2: Disco right punch up, left arm down, lean right
            cx = 0.30 * snap
            bob = 0.03 * (1.0 - snap)
            arm_l_y = 0.08
            arm_r_y = -0.38 - 0.10 * snap
            leg_l_x, leg_r_x = cx - 0.28, cx + 0.44
        else:
            # Beat 3: Squat drop & wide arms out
            cx = 0.0
            bob = 0.10 * snap
            arm_l_y = -0.06
            arm_r_y = -0.06
            leg_l_x, leg_r_x = -0.56, 0.56

        hx, hy = cx, -0.32 + bob
        sh_y = -0.16 + bob
        hip_y = 0.10 + bob * 0.5

        head_c = _pal((0.92 + beat_idx * 0.07) % 1.0)
        body_c = _pal((0.45 + beat_idx * 0.07) % 1.0)
        leg_c = _pal((0.10 + beat_idx * 0.07) % 1.0)
        bright = max(0.32, min(1.0, 0.35 + rms * 0.35 + beat_p * 0.55))

        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            d_head = abs(math.hypot(kx - hx, ky - hy))
            d_torso = _seg_dist(kx, ky, cx, hy + 0.12, cx, hip_y)
            d_arm_l = _seg_dist(kx, ky, cx - 0.06, sh_y, cx - 0.56, arm_l_y)
            d_arm_r = _seg_dist(kx, ky, cx + 0.06, sh_y, cx + 0.56, arm_r_y)
            d_leg_l = _seg_dist(kx, ky, cx - 0.04, hip_y, leg_l_x, 0.42)
            d_leg_r = _seg_dist(kx, ky, cx + 0.04, hip_y, leg_r_x, 0.42)

            w_head = max(0.0, 1.0 - max(0.0, d_head - 0.06) / 0.13)
            w_body = max(0.0, 1.0 - min(d_torso, d_arm_l, d_arm_r) / 0.14)
            w_legs = max(0.0, 1.0 - min(d_leg_l, d_leg_r) / 0.14)

            best_w = max(w_head, w_body, w_legs)
            if best_w < 0.08:
                per_key[str(b_idx)] = "#000000"
            else:
                if w_head >= w_body and w_head >= w_legs:
                    rc = head_c
                elif w_body >= w_legs:
                    rc = body_c
                else:
                    rc = leg_c
                lvl = min(1.0, best_w * bright)
                per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * lvl), int(rc[1] * lvl), int(rc[2] * lvl)))
        return per_key

    if style in ("music_shape_morph", "music_shape_circle", "music_shape_triangle", "music_shape_rect"):
        if silent:
            return _blackout()
        energy = min(1.0, rms * 0.55 + beat_p * 0.70)
        if style == "music_shape_circle":
            shape_idx = 0
        elif style == "music_shape_triangle":
            shape_idx = 1
        elif style == "music_shape_rect":
            shape_idx = 2
        else:
            # Morph cleanly switches shape ON EVERY BEAT instead of timer!
            shape_idx = beat_idx % 3

        scale = 0.24 + energy * 0.54
        rot = phase * 0.55 + beat_idx * 0.65
        cr, sr = math.cos(rot), math.sin(rot)
        sqrt3 = 1.7320508
        for b_idx, kx, ky, r_phys, th in _RK61_KEY_GEOM:
            if shape_idx == 0:
                sd = r_phys - (0.14 + energy * 0.72)
            elif shape_idx == 1:
                rx = kx * cr - ky * sr
                ry = kx * sr + ky * cr
                px = abs(rx) - scale
                py = -ry + scale / sqrt3
                if px + sqrt3 * py > 0.0:
                    px, py = (px - sqrt3 * py) * 0.5, (-sqrt3 * px - py) * 0.5
                px -= max(-2.0 * scale, min(0.0, px))
                sd = -math.hypot(px, py) * (1.0 if py >= 0.0 else -1.0)
            else:
                hx_box = 0.22 + energy * 1.05
                hy_box = 0.12 + energy * 0.34
                dx = abs(kx) - hx_box
                dy = abs(ky) - hy_box
                sd = math.hypot(max(dx, 0.0), max(dy, 0.0)) + min(max(dx, dy), 0.0)
            outline = max(0.0, 1.0 - abs(sd) / (0.13 + 0.05 * beat_p))
            if outline <= 0.02:
                per_key[str(b_idx)] = "#000000"
            else:
                lvl = min(1.0, outline * (0.35 + 0.35 * energy + 0.55 * beat_p))
                hue_t = ((th / (2.0 * math.pi)) + phase * 0.15 + beat_idx * 0.12) % 1.0
                rc = _pal(hue_t)
                per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * lvl), int(rc[1] * lvl), int(rc[2] * lvl)))
        return per_key

    if style == "music_radar_sweep":
        if silent:
            return _blackout()
        # Beam sweeps smoothly ONLY during beat impulse, jumping target angle on beats
        sweep = (phase * 1.75 + beat_idx * 0.45) % (2.0 * math.pi)
        energy = min(1.0, rms * 0.55 + beat_p * 0.72)
        target_th = (beat_idx * 1.85) % (2.0 * math.pi) - math.pi
        for b_idx, _kx, _ky, r_phys, th in _RK61_KEY_GEOM:
            diff = (sweep - th) % (2.0 * math.pi)
            tail = math.exp(-diff * (2.10 - 0.75 * energy))
            # Beat blip locked to beat_idx angle
            blip_d = abs(((th - target_th + math.pi) % (2.0 * math.pi)) - math.pi)
            blip = (max(0.0, 1.0 - blip_d / 0.45) * max(0.0, 1.0 - abs(r_phys - 0.65) / 0.35)) * beat_p
            lvl = max(0.0, min(1.0, max(tail * (0.24 + 0.38 * energy + 0.55 * beat_p), blip)))
            if lvl < 0.09:
                per_key[str(b_idx)] = "#000000"
            else:
                rc = _pal((r_phys * 0.6 + diff / (2.0 * math.pi) + beat_idx * 0.06) % 1.0)
                per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * lvl), int(rc[1] * lvl), int(rc[2] * lvl)))
        return per_key

    if style == "music_kaleidoscope":
        if silent:
            return _blackout()
        energy = min(1.0, rms * 0.55 + beat_p * 0.72)
        for b_idx, _kx, _ky, r_phys, th in _RK61_KEY_GEOM:
            petal = max(0.0, math.cos(4.0 * th + phase * 1.55) * math.sin(r_phys * 6.5 - phase * 1.95))
            lvl = max(0.0, min(1.0, (petal ** 0.85) * (0.22 + 0.38 * energy + 0.58 * beat_p)))
            if lvl < 0.12:
                per_key[str(b_idx)] = "#000000"
            else:
                rc = _pal((abs(th) / math.pi + r_phys * 0.45 - phase * 0.12 + beat_idx * 0.08) % 1.0)
                per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * lvl), int(rc[1] * lvl), int(rc[2] * lvl)))
        return per_key

    if style == "music_diamond_echo":
        if silent:
            return _blackout()
        energy = min(1.0, rms * 0.55 + beat_p * 0.75)
        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            manh = abs(kx) * 0.68 + abs(ky) * 1.15
            wave = abs(((manh - phase * 0.58) % 0.65) - 0.325)
            ring = max(0.0, 1.0 - wave / (0.12 + 0.05 * beat_p))
            if ring <= 0.04:
                per_key[str(b_idx)] = "#000000"
            else:
                lvl = max(0.0, min(1.0, ring * (0.25 + 0.35 * energy + 0.60 * beat_p)))
                rc = _pal((manh * 0.7 - phase * 0.16 + beat_idx * 0.10) % 1.0)
                per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * lvl), int(rc[1] * lvl), int(rc[2] * lvl)))
        return per_key

    if style == "music_lissajous":
        # Lissajous knot whips forward on beat phase, twists harmonic ratio on every beat_idx, expands with beat+rms
        if silent:
            return _blackout()
        energy = min(1.0, rms * 0.55 + beat_p * 0.72)
        ax = 0.16 + energy * 1.15
        ay = 0.08 + energy * 0.38
        r_glow = 0.38 + 0.26 * energy
        # Swap harmonic X/Y frequencies gently by beat_idx % 3 so knot shape changes on beat phrases
        fy_mul = (1.10, 1.55, 0.85)[beat_idx % 3]
        lx = ax * math.sin(phase * 1.85)
        ly = ay * math.sin(phase * fy_mul + math.pi * 0.25)
        lx2 = ax * math.sin(phase * 1.85 - 0.38)
        ly2 = ay * math.sin(phase * fy_mul + math.pi * 0.25 - 0.26)
        lx3 = ax * math.sin(phase * 1.85 - 0.76)
        ly3 = ay * math.sin(phase * fy_mul + math.pi * 0.25 - 0.52)
        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            d1 = math.hypot(kx - lx, ky - ly)
            d2 = math.hypot(kx - lx2, ky - ly2)
            d3 = math.hypot(kx - lx3, ky - ly3)
            glow = max(
                max(0.0, 1.0 - d1 / r_glow),
                0.78 * max(0.0, 1.0 - d2 / r_glow),
                0.54 * max(0.0, 1.0 - d3 / r_glow),
            )
            lvl = min(1.0, glow * (0.22 + 0.42 * energy + 0.58 * beat_p))
            if lvl < 0.05:
                per_key[str(b_idx)] = "#000000"
            else:
                rc = _pal((d1 + phase * 0.16 + beat_idx * 0.11) % 1.0)
                per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * lvl), int(rc[1] * lvl), int(rc[2] * lvl)))
        return per_key

    if style == "music_sunset_horizon":
        if silent:
            return _blackout()
        sun_x = 0.45 * math.sin(phase * 0.35 + (beat_idx % 4) * 0.22)
        sun_r = 0.28 + min(0.42, rms * 0.18 + beat_p * 0.38)
        wave_energy = min(1.0, 0.15 + bass * 0.55 + beat_p * 0.65)
        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            if ky < 0.03:
                d_sun = math.hypot(kx - sun_x, ky + 0.24)
                if d_sun <= sun_r:
                    stripe = 0.35 if (ky > -0.14 and int((ky + 0.5) * 18) % 2 == 1 and beat_p < 0.45) else 1.0
                    lvl = min(1.0, (1.0 - (d_sun / max(0.25, sun_r)) * 0.45) * stripe * (0.35 + 0.35 * mids + 0.60 * beat_p))
                    c = _lerp_rgb((255, 45, 115), (255, 225, 65), max(0.0, 1.0 - d_sun / sun_r))
                    per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
                else:
                    twi = min(1.0, 0.06 + high * 0.55 + beat_p * 0.22)
                    c = _lerp_rgb((45, 8, 120), (245, 25, 130), max(0.0, (ky + 0.5) * 1.6))
                    per_key[str(b_idx)] = rgb_to_hex((int(c[0] * twi), int(c[1] * twi), int(c[2] * twi)))
            else:
                wave = 0.5 + 0.5 * math.sin(kx * 3.8 - phase * 1.85 + ky * 4.5)
                lvl = max(0.06, min(1.0, (wave ** 1.35) * wave_energy + beat_p * 0.32))
                c = _lerp_rgb((0, 55, 175), (0, 245, 235), wave)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
        return per_key

    if style == "music_outrun_grid":
        if silent:
            return _blackout()
        energy = min(1.0, rms * 0.52 + beat_p * 0.72)
        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            if ky < -0.18:
                glow = max(0.08, min(1.0, 0.12 + (1.0 - min(1.0, abs(kx) * 0.8)) * (0.28 + 0.72 * energy)))
                c = _lerp_rgb((150, 20, 255), (255, 175, 25), max(0.0, 1.0 - abs(kx) * 0.8))
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * glow), int(c[1] * glow), int(c[2] * glow)))
            else:
                persp = 1.0 / max(0.25, ky + 0.35)
                grid_x = abs(math.sin(kx * persp * 1.6))
                # Forward road grid scrolls strictly with beat-propelled phase!
                grid_y = abs(math.sin((ky * 6.5) - phase * 2.1))
                line = max(0.0, 1.0 - min(grid_x, grid_y) * 2.2)
                if line < 0.08:
                    per_key[str(b_idx)] = "#000000"
                else:
                    lvl = min(1.0, line * (0.24 + 0.42 * energy + 0.58 * beat_p))
                    c = _lerp_rgb((255, 20, 145), (0, 240, 255), min(1.0, grid_x)) if (beat_idx % 2 == 0) else _lerp_rgb((0, 240, 255), (255, 20, 145), min(1.0, grid_x))
                    per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
        return per_key

    if style == "music_vice_palm":
        if silent:
            return _blackout()
        # Left palm tree leans left/right ON EACH BEAT (`beat_idx % 2`), right side shows live cyan skyline EQ
        lean = (0.85 if beat_idx % 2 == 0 else -0.85) * (0.45 + 0.55 * beat_p)
        trunk_shift = 0.35 * lean
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            if col <= 5:
                in_canopy = row_b >= 2 and abs(col - (2.5 + lean)) <= 2.4
                in_trunk = row_b < 2 and abs(col - (2.5 + trunk_shift * (row_b / 2.0))) <= 0.75
                if not (in_canopy or in_trunk):
                    per_key[str(b_idx)] = "#000000"
                else:
                    lvl = min(1.0, 0.25 + b[col] * 0.40 + beat_p * 0.65)
                    c = _lerp_rgb((175, 20, 255), (255, 30, 155), row_b / 4.0)
                    per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
            else:
                bv = b[min(13, col)]
                lvl_h = bv * 5.0 + beat_p * 0.95
                if lvl_h <= row_b + 0.2:
                    per_key[str(b_idx)] = "#000000"
                else:
                    frac = max(0.25, min(1.0, lvl_h - row_b))
                    c = _lerp_rgb((0, 185, 255), (0, 255, 205), row_b / 4.0)
                    per_key[str(b_idx)] = rgb_to_hex((int(c[0] * frac), int(c[1] * frac), int(c[2] * frac)))
        return per_key

    if style == "music_cassette_eq":
        if silent:
            return _blackout()
        energy = min(1.0, rms * 0.55 + beat_p * 0.72)
        spin_dir = 1.0 if (beat_idx % 8) < 4 else -1.0
        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            d_l = math.hypot(kx + 0.78, ky)
            d_r = math.hypot(kx - 0.78, ky)
            best_d = min(d_l, d_r)
            if 0.16 <= best_d <= 0.48:
                ang = math.atan2(ky, (kx + 0.78) if d_l <= d_r else (kx - 0.78))
                # Reel spokes rotate strictly on beat phase bursts
                spoke = max(0.10, 0.5 + 0.5 * math.cos(3.0 * ang - phase * 2.4 * spin_dir))
                lvl = min(1.0, spoke * (0.25 + 0.40 * energy + 0.55 * beat_p))
                c = (255, 45, 165) if d_l <= d_r else (0, 240, 225)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
            elif abs(kx) < (0.14 + 0.32 * energy) and abs(ky) < 0.28:
                lvl = min(1.0, 0.20 + rms * 0.45 + beat_p * 0.65)
                c = _lerp_rgb((160, 40, 255), (255, 190, 40), energy)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
            else:
                per_key[str(b_idx)] = "#000000"
        return per_key

    if style == "music_synth_scanlines":
        if silent:
            return _blackout()
        # Scanline row hops cleanly across rows per beat phase + beat thickness flash
        row_seq = (0, 2, 4, 3, 1)
        scan_row = row_seq[beat_idx % len(row_seq)] * (0.4 + 0.6 * min(1.0, beat_p + 0.35)) + 0.6 * math.sin(phase * 1.4)
        scan_row = max(0.0, min(4.0, scan_row))
        energy = min(1.0, rms * 0.52 + beat_p * 0.72)
        thick = 0.85 + 0.85 * beat_p
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            d = abs(row_b - scan_row)
            if d > thick:
                per_key[str(b_idx)] = "#000000"
            else:
                lvl = min(1.0, (1.0 - d / thick) * (0.28 + 0.38 * energy + 0.58 * beat_p))
                c = _lerp_rgb((255, 20, 155), (0, 245, 220), (col / 13.0 + beat_idx * 0.14) % 1.0)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
        return per_key

    if style == "music_vice_dual_chase":
        if silent:
            return _blackout()
        # Dual chasers sprint along the keyboard driven ONLY by beat momentum + beat_idx jumps
        p_pink = ((phase * 4.2) + beat_idx * 1.5) % 14.0
        p_cyan = 13.0 - (((phase * 4.2) + beat_idx * 1.5 + 4.5) % 14.0)
        for b_idx, col, _row_b, _dist in _RK61_KEY_META:
            dp = abs(col - p_pink)
            dc = abs(col - p_cyan)
            wp = max(0.0, 1.0 - dp / (1.8 + 1.2 * beat_p)) * min(1.0, 0.20 + bass * 0.48 + beat_p * 0.65)
            wc = max(0.0, 1.0 - dc / (1.8 + 1.2 * high)) * min(1.0, 0.20 + high * 0.62 + beat_p * 0.35)
            if max(wp, wc) < 0.06:
                per_key[str(b_idx)] = "#000000"
            else:
                r = min(255, int(255 * wp))
                g = min(255, int(25 * wp + 245 * wc))
                bl = min(255, int(155 * wp + 230 * wc))
                per_key[str(b_idx)] = rgb_to_hex((r, g, bl))
        return per_key

    if style == "music_vapor_rain":
        if silent:
            return _blackout()
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            drop_y = 4.0 - ((phase * 1.75 + beat_idx * 0.75 + (col * 1.93) % 5.0) % 5.6)
            d_drop = drop_y - row_b
            if 0.0 <= d_drop < 2.2 and (b[col] > 0.12 or beat_p > 0.35):
                lvl = min(1.0, (1.0 - d_drop / 2.3) * (0.25 + 0.48 * b[col] + 0.55 * beat_p))
                c = (255, 25, 160) if (col + beat_idx) % 2 == 0 else (0, 245, 220)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
            elif row_b == 0 and (bass > 0.15 or beat_p > 0.35):
                lvl = min(1.0, bass * 0.55 + beat_p * 0.72)
                per_key[str(b_idx)] = rgb_to_hex((int(145 * lvl), int(25 * lvl), int(255 * lvl)))
            else:
                per_key[str(b_idx)] = "#000000"
        return per_key

    if style == "music_arcade_spectrum":
        tiers = [(120, 20, 255), (225, 20, 220), (255, 30, 120), (255, 110, 0), (255, 225, 50)]
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            band_v = min(1.0, b[col] * 0.88 + beat_p * 0.36)
            if band_v < 0.06:
                per_key[str(b_idx)] = "#000000"
                continue
            lvl = band_v * 5.2
            rc = tiers[row_b]
            if lvl >= row_b + 0.65:
                per_key[str(b_idx)] = rgb_to_hex(rc)
            elif lvl > row_b:
                frac = max(0.15, min(1.0, (lvl - row_b) / 0.65))
                per_key[str(b_idx)] = rgb_to_hex((int(rc[0] * frac), int(rc[1] * frac), int(rc[2] * frac)))
            else:
                per_key[str(b_idx)] = "#000000"
        return per_key

    if style == "music_laser_bounce":
        # TRUE beat-snapping corner-to-corner laser ricochet! Every beat_idx snaps to a fresh diagonal wall path
        if silent:
            return _blackout()
        energy = min(1.0, rms * 0.50 + beat_p * 0.75)
        ricochet_paths = (
            ((-1.25, -0.45, 1.25, 0.45), (1.15, -0.45, -1.15, 0.45)),
            ((-0.95, 0.45, 1.35, -0.30), (-1.35, -0.30, 0.95, 0.45)),
            ((-0.35, -0.45, 0.65, 0.45), (0.35, -0.45, -0.65, 0.45)),
            ((-1.35, 0.15, 1.35, -0.15), (-0.75, 0.45, 0.75, -0.45)),
        )
        p1, p2 = ricochet_paths[beat_idx % len(ricochet_paths)]
        jitter = 0.18 * math.sin(phase * 1.9)
        beam_w = 0.21 + 0.13 * beat_p
        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            d1 = _seg_dist(kx, ky, p1[0] + jitter, p1[1], p1[2] - jitter, p1[3])
            d2 = _seg_dist(kx, ky, p2[0] - jitter, p2[1], p2[2] + jitter, p2[3])
            w1 = max(0.0, 1.0 - d1 / beam_w)
            w2 = max(0.0, 1.0 - d2 / beam_w)
            if max(w1, w2) < 0.06:
                per_key[str(b_idx)] = "#000000"
            elif w1 >= w2:
                lvl = min(1.0, w1 * (0.20 + 0.35 * energy + 0.68 * beat_p))
                c1 = (255, 25, 165) if (beat_idx % 2 == 0) else (0, 245, 225)
                per_key[str(b_idx)] = rgb_to_hex((int(c1[0] * lvl), int(c1[1] * lvl), int(c1[2] * lvl)))
            else:
                lvl = min(1.0, w2 * (0.20 + 0.35 * energy + 0.68 * beat_p))
                c2 = (0, 245, 225) if (beat_idx % 2 == 0) else (255, 25, 165)
                per_key[str(b_idx)] = rgb_to_hex((int(c2[0] * lvl), int(c2[1] * lvl), int(c2[2] * lvl)))
        return per_key

    if style == "music_miami_heartbeat":
        if silent:
            return _blackout()
        # Tight dot between beats, explodes to full width ONLY on beat + bass punch
        energy = min(1.0, rms * 0.38 + bass * 0.25 + beat_p * 0.78)
        reach = 0.10 + energy * 1.45
        for b_idx, _kx, _ky, r_phys, _th in _RK61_KEY_GEOM:
            if r_phys <= reach:
                edge = max(0.0, 1.0 - abs(r_phys - reach * 0.78) / 0.36)
                lvl = min(1.0, (0.35 + 0.65 * edge) * (0.26 + 0.34 * energy + 0.62 * beat_p))
                c_pair = ((255, 200, 40), (255, 20, 145)) if (beat_idx % 2 == 0) else ((0, 245, 225), (255, 20, 145))
                c = _lerp_rgb(c_pair[0], c_pair[1], min(1.0, r_phys / max(0.25, reach)))
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
            else:
                bg = max(0.03, min(0.12, rms * 0.12))
                per_key[str(b_idx)] = rgb_to_hex((0, int(190 * bg), int(220 * bg)))
        return per_key

    # music_ripple: true beat-launched hollow ripples expanding outward on beat momentum
    if silent:
        return _blackout()
    punch = min(1.0, bass * 0.45 + mids * 0.20 + beat_p * 0.72)
    for b_idx, _kx, _ky, r_phys, _th in _RK61_KEY_GEOM:
        wave = max(0.0, math.sin(r_phys * 7.5 - phase * 2.25))
        if wave < 0.12 or punch < 0.06:
            per_key[str(b_idx)] = "#000000"
            continue
        energy = min(1.0, wave * (0.24 + 0.38 * punch + 0.58 * beat_p))
        rgb = _pal((r_phys * 0.75 - phase * 0.14 + beat_idx * 0.08) % 1.0)
        per_key[str(b_idx)] = rgb_to_hex((int(rgb[0] * energy), int(rgb[1] * energy), int(rgb[2] * energy)))
    return per_key

def compute_rk61_sw_frame(
    style: str,
    phase: float,
    primary_hex: str = "#FF003C",
    palette: str = "rog",
    cpu_temp: int = 55,
    gpu_temp: int = 50,
) -> Dict[str, str]:
    """Generates custom 61-key software animations for RK61 (25 effects + thermal)."""
    pc = parse_hex_color(primary_hex)
    per_key: Dict[str, str] = {}

    def _pal(t: float) -> Tuple[int, int, int]:
        return _palette_color(palette, t, pc) if palette != "mono" else pc

    if style == "sw_rk_rog_sleep":
        # Signature GL553VD sleep animation: flicker/blink 2 times, pause, then wave Left -> Right
        u = (phase * 0.14) % 1.0
        if 0.00 <= u < 0.08:
            pulse = math.sin((u / 0.08) * math.pi)
            c = _pal(0.85)
            hx = rgb_to_hex((int(c[0] * pulse), int(c[1] * pulse), int(c[2] * pulse)))
            for b_idx, *_ in _RK61_KEY_META:
                per_key[str(b_idx)] = hx
            return per_key
        if 0.14 <= u < 0.22:
            pulse = math.sin(((u - 0.14) / 0.08) * math.pi)
            c = _pal(0.85)
            hx = rgb_to_hex((int(c[0] * pulse), int(c[1] * pulse), int(c[2] * pulse)))
            for b_idx, *_ in _RK61_KEY_META:
                per_key[str(b_idx)] = hx
            return per_key
        if 0.30 <= u < 0.80:
            wave_x = -2.2 + ((u - 0.30) / 0.50) * 17.4
            for b_idx, col, row_b, _dist in _RK61_KEY_META:
                d = abs((col + row_b * 0.25) - wave_x)
                if d > 2.6:
                    per_key[str(b_idx)] = "#000000"
                else:
                    lvl = max(0.0, 1.0 - d / 2.6) ** 1.15
                    c = _pal((col / 13.0) % 1.0)
                    per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
            return per_key
        for b_idx, *_ in _RK61_KEY_META:
            per_key[str(b_idx)] = "#000000"
        return per_key

    if style == "sw_rk_heartbeat":
        # Double-thump cardiac pulse expanding outward from center ("lub-DUB ... lub-DUB")
        u = (phase * 0.22) % 1.0
        beat1 = math.exp(-((u - 0.12) ** 2) / 0.0022)
        beat2 = 0.82 * math.exp(-((u - 0.29) ** 2) / 0.0028)
        pulse = min(1.0, max(beat1, beat2))
        reach = 0.20 + pulse * 1.35
        for b_idx, _kx, _ky, r_phys, _th in _RK61_KEY_GEOM:
            if r_phys <= reach + 0.15 and pulse > 0.04:
                lvl = max(0.0, min(1.0, pulse * (1.0 - r_phys / max(0.35, reach + 0.25))))
                c = _pal(0.90 if beat1 >= beat2 else 0.72)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
            else:
                per_key[str(b_idx)] = "#000000"
        return per_key

    if style == "sw_rk_meteors":
        # Diagonal shooting meteors streaking top-right -> bottom-left with fading ember trails
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            best = 0.0
            for m in range(3):
                prog = (phase * 0.85 + m * 2.15) % 4.5
                mx = 15.0 - prog * 4.2 - m * 2.5
                my = 5.2 - prog * 1.5
                dx = col - mx
                dy = row_b - my
                # Trail extends behind (+x, +y)
                proj = dx * 0.92 + dy * 0.39
                perp = abs(-dx * 0.39 + dy * 0.92)
                if 0.0 <= proj < 4.5 and perp < 0.85:
                    trail = (1.0 - proj / 4.5) * (1.0 - perp / 0.85)
                    best = max(best, trail)
            if best < 0.06:
                per_key[str(b_idx)] = "#000000"
            else:
                c = (255, 245, 225) if best > 0.78 else _pal((col / 13.0) % 1.0)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * best), int(c[1] * best), int(c[2] * best)))
        return per_key

    if style == "sw_rk_lightning":
        # Deep stormy night backdrop punctured by jagged multi-bolt flashes
        u = (phase * 0.35) % 3.0
        flash = max(0.0, math.exp(-((u - 0.5) ** 2) / 0.008), 0.75 * math.exp(-((u - 0.72) ** 2) / 0.006))
        bolt_x = 3.0 + (int(phase * 0.35 / 3.0) * 5 % 9)
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            jag = math.sin(row_b * 2.3 + bolt_x) * 1.1
            d_bolt = abs(col - (bolt_x + jag))
            if flash > 0.12 and d_bolt < 1.35:
                lvl = min(1.0, flash * (1.0 - d_bolt / 1.4))
                c = _lerp_rgb((80, 180, 255), (255, 255, 255), lvl)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
            else:
                cloud = 0.08 + 0.08 * math.sin(phase * 0.7 + col * 0.5)
                per_key[str(b_idx)] = rgb_to_hex((int(20 * cloud), int(45 * cloud), int(140 * cloud)))
        return per_key

    if style == "sw_rk_dna_helix":
        # Smoothly twisting dual-color DNA strand across all 5 rows
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            y1 = 2.0 + 1.85 * math.sin(col * 0.55 - phase * 0.9)
            y2 = 2.0 + 1.85 * math.sin(col * 0.55 - phase * 0.9 + math.pi)
            w1 = max(0.0, 1.0 - abs(row_b - y1) / 1.15)
            w2 = max(0.0, 1.0 - abs(row_b - y2) / 1.15)
            if max(w1, w2) < 0.08:
                per_key[str(b_idx)] = "#000000"
            elif w1 >= w2:
                c = _pal(0.88)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * w1), int(c[1] * w1), int(c[2] * w1)))
            else:
                c = _pal(0.15)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * w2), int(c[1] * w2), int(c[2] * w2)))
        return per_key

    if style == "sw_rk_pong":
        # Arcade Pong rally: two auto-tracking paddles + bouncing neon ball
        bx = 6.5 + 5.6 * math.sin(phase * 0.85)
        by = 2.0 + 1.8 * math.sin(phase * 1.45)
        pad_l_y = max(0.8, min(3.2, by + 0.4 * math.sin(phase * 0.6)))
        pad_r_y = max(0.8, min(3.2, by - 0.4 * math.cos(phase * 0.6)))
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            d_ball = math.hypot((col - bx) * 0.65, row_b - by)
            if d_ball < 1.05:
                lvl = max(0.3, 1.0 - d_ball / 1.1)
                c = (255, 255, 255) if d_ball < 0.55 else _pal(0.55)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
            elif col == 0 and abs(row_b - pad_l_y) <= 1.0:
                per_key[str(b_idx)] = rgb_to_hex(_pal(0.90))
            elif col == 13 and abs(row_b - pad_r_y) <= 1.0:
                per_key[str(b_idx)] = rgb_to_hex(_pal(0.12))
            else:
                per_key[str(b_idx)] = "#000000"
        return per_key

    if style == "sw_rk_snake_chase":
        # Serpentine neon snake slithering across all 5 rows (70 total path steps)
        head_pos = (phase * 4.5) % 70.0
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            step = row_b * 14 + (col if row_b % 2 == 0 else (13 - col))
            dist_behind = (head_pos - step) % 70.0
            if dist_behind < 11.0:
                lvl = max(0.12, 1.0 - dist_behind / 11.0)
                c = (255, 255, 255) if dist_behind < 1.1 else _pal((step / 70.0 + phase * 0.08) % 1.0)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
            else:
                per_key[str(b_idx)] = "#000000"
        return per_key

    if style == "sw_rk_spiral":
        # Hypnotic Archimedean galaxy spiral spinning smoothly around keyboard center
        for b_idx, _kx, _ky, r_phys, th in _RK61_KEY_GEOM:
            arm = max(0.0, math.sin(3.0 * th - r_phys * 5.2 - phase * 1.15))
            if arm < 0.12:
                per_key[str(b_idx)] = "#000000"
            else:
                c = _pal((th / (2.0 * math.pi) + r_phys * 0.35 - phase * 0.08) % 1.0)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * arm), int(c[1] * arm), int(c[2] * arm)))
        return per_key

    if style == "sw_rk_fireworks":
        # Rockets launch upward & burst into expanding spherical rings
        u = (phase * 0.45) % 2.4
        burst_x = 0.75 * math.sin(int((phase * 0.45) / 2.4) * 2.7)
        burst_y = -0.10
        hue_base = (int((phase * 0.45) / 2.4) * 0.37) % 1.0
        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            if u < 0.55:
                # Rocket rising from bottom row
                ry = 0.48 - (u / 0.55) * (0.48 - burst_y)
                d = math.hypot(kx - burst_x, ky - ry)
                lvl = max(0.0, 1.0 - d / 0.24)
                per_key[str(b_idx)] = rgb_to_hex((255, int(210 * lvl), int(110 * lvl))) if lvl > 0.05 else "#000000"
            else:
                t_b = (u - 0.55) / 1.85
                rad = t_b * 1.35
                fade = max(0.0, 1.0 - t_b) ** 0.75
                d = math.hypot(kx - burst_x, ky - burst_y)
                ring = max(0.0, 1.0 - abs(d - rad) / 0.22)
                lvl = ring * fade
                if lvl < 0.05:
                    per_key[str(b_idx)] = "#000000"
                else:
                    c = _pal((hue_base + d * 0.4) % 1.0)
                    per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
        return per_key

    if style == "sw_rk_lava_lamp":
        # Organic merging metaball blobs drifting smoothly across the keyboard
        blobs = [
            (0.95 * math.sin(phase * 0.42), 0.28 * math.cos(phase * 0.55), 0.15),
            (1.05 * math.cos(phase * 0.33 + 1.5), 0.32 * math.sin(phase * 0.48), 0.55),
            (0.80 * math.sin(phase * 0.52 + 3.0), -0.25 * math.cos(phase * 0.37), 0.88),
        ]
        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            field = 0.0
            best_t = 0.0
            best_f = 0.0
            for bx, by, bt in blobs:
                f = 0.085 / max(0.03, (kx - bx) ** 2 + (ky - by) ** 2 + 0.05)
                field += f
                if f > best_f:
                    best_f = f
                    best_t = bt
            lvl = max(0.05, min(1.0, (field - 0.55) * 0.75))
            c = _pal(best_t)
            per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
        return per_key

    if style == "sw_rk_beacon":
        # Dual opposite lighthouse beams sweeping 360 degrees
        ang = (phase * 0.85) % (2.0 * math.pi)
        for b_idx, _kx, _ky, r_phys, th in _RK61_KEY_GEOM:
            d1 = abs(((th - ang + math.pi) % (2.0 * math.pi)) - math.pi)
            d2 = abs(((th - ang) % (2.0 * math.pi)) - math.pi)
            beam1 = max(0.0, 1.0 - d1 / 0.55)
            beam2 = max(0.0, 1.0 - d2 / 0.55)
            if max(beam1, beam2) < 0.06:
                per_key[str(b_idx)] = "#000000"
            elif beam1 >= beam2:
                c = _pal(0.88)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * beam1), int(c[1] * beam1), int(c[2] * beam1)))
            else:
                c = _pal(0.12)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * beam2), int(c[1] * beam2), int(c[2] * beam2)))
        return per_key

    if style == "sw_rk_ripple_drop":
        # Raindrops hitting water puddles and expanding concentric ripples
        drops = [(-0.65, -0.10, 0.0), (0.55, 0.12, 1.5)]
        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            best = 0.0
            best_t = 0.0
            for dx, dy, offset in drops:
                t_d = (phase * 0.55 + offset) % 2.4
                rad = t_d * 0.85
                fade = max(0.0, 1.0 - t_d / 2.4)
                d = math.hypot(kx - dx, ky - dy)
                ring = max(0.0, 1.0 - abs(d - rad) / 0.20) * fade
                if ring > best:
                    best = ring
                    best_t = (d * 0.6 + offset * 0.25) % 1.0
            if best < 0.05:
                per_key[str(b_idx)] = "#000000"
            else:
                c = _pal(best_t)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * best), int(c[1] * best), int(c[2] * best)))
        return per_key

    if style == "sw_rk_cyber_glitch":
        # Neon cyber grid with periodic scanline color glitches
        tick_i = int(phase * 3.0)
        glitch_row = (tick_i * 7) % 5 if (tick_i % 5 == 0) else -1
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            if row_b == glitch_row:
                per_key[str(b_idx)] = "#00F5FF" if (col + tick_i) % 2 == 0 else "#FF007A"
            else:
                pulse = 0.25 + 0.55 * (0.5 + 0.5 * math.sin(phase * 0.9 + col * 0.4 - row_b * 0.7))
                c = _pal(0.18 if (col + row_b) % 2 == 0 else 0.82)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * pulse), int(c[1] * pulse), int(c[2] * pulse)))
        return per_key

    if style == "sw_rk_checker_morph":
        # Smooth phase-inverting diagonal kaleidoscope checkerboard
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            mix = 0.5 + 0.5 * math.sin(phase * 1.1) * math.cos((col + row_b) * math.pi * 0.5)
            c = _lerp_rgb(_pal(0.08), _pal(0.92), mix)
            per_key[str(b_idx)] = rgb_to_hex(c)
        return per_key

    if style == "sw_rk_sunset_waves":
        # Warm glowing sun hovering top-center over rolling teal/indigo ocean waves
        sun_x = 0.45 * math.sin(phase * 0.25)
        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            if ky < 0.02:
                d_sun = math.hypot(kx - sun_x, ky + 0.24)
                if d_sun < 0.45:
                    lvl = max(0.3, 1.0 - d_sun / 0.55)
                    c = _lerp_rgb((255, 70, 0), (255, 225, 60), lvl)
                    per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
                else:
                    # Deep twilight sky gradient
                    t_sky = max(0.0, min(1.0, (ky + 0.5) * 1.8))
                    per_key[str(b_idx)] = rgb_to_hex(_lerp_rgb((55, 10, 120), (255, 45, 75), t_sky * 0.55))
            else:
                wave = 0.45 + 0.55 * math.sin(kx * 3.5 - phase * 1.3 + ky * 4.0)
                c = _lerp_rgb((0, 65, 185), (0, 235, 255), wave)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * (0.4 + 0.6 * wave)), int(c[1] * (0.4 + 0.6 * wave)), int(c[2] * (0.4 + 0.6 * wave))))
        return per_key

    if style == "sw_rk_police_sweep":
        # Smooth rotating Red & Blue tactical lightbar sweeping left <-> right
        u = (phase * 0.9) % 2.0
        for b_idx, col, _row_b, _dist in _RK61_KEY_META:
            side = col / 13.0
            if u < 1.0:
                beam = max(0.0, 1.0 - abs(side - u) * 2.2)
                c = (255, 0, 35)
            else:
                beam = max(0.0, 1.0 - abs(side - (2.0 - u)) * 2.2)
                c = (0, 110, 255)
            per_key[str(b_idx)] = rgb_to_hex((int(c[0] * beam), int(c[1] * beam), int(c[2] * beam))) if beam > 0.05 else "#000000"
        return per_key

    if style == "sw_rk_starfield":
        # Hyperdrive warp stars streaking outward from keyboard center
        for b_idx, kx, ky, r_phys, th in _RK61_KEY_GEOM:
            ray = abs(((r_phys - phase * 0.55 + (b_idx % 7) * 0.25) % 0.85) - 0.15)
            if ray < 0.13 and r_phys > 0.10:
                lvl = max(0.25, (1.0 - ray / 0.13) * min(1.0, r_phys * 0.9))
                c = _pal((abs(th) / math.pi) % 1.0)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
            else:
                per_key[str(b_idx)] = "#000000"
        return per_key

    if style == "sw_rk_aurora_curtain":
        # Shimmering northern lights curtains swaying gracefully across columns
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            sway = math.sin(col * 0.45 + phase * 0.75) * math.cos(row_b * 0.55 - phase * 0.45)
            lvl = max(0.12, min(1.0, 0.52 + 0.48 * sway))
            c = _lerp_rgb((0, 255, 115), (155, 40, 255), 0.5 + 0.5 * math.sin(col * 0.35 - phase * 0.4))
            per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
        return per_key

    if style == "sw_rk_orb_orbit":
        # Binary twin glowing orbs orbiting center with colorful trails
        o1x, o1y = 0.85 * math.cos(phase * 0.95), 0.34 * math.sin(phase * 0.95)
        o2x, o2y = -o1x, -o1y
        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            d1 = math.hypot(kx - o1x, ky - o1y)
            d2 = math.hypot(kx - o2x, ky - o2y)
            w1 = max(0.0, 1.0 - d1 / 0.55)
            w2 = max(0.0, 1.0 - d2 / 0.55)
            if max(w1, w2) < 0.06:
                per_key[str(b_idx)] = "#000000"
            elif w1 >= w2:
                c = _pal(0.90)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * w1), int(c[1] * w1), int(c[2] * w1)))
            else:
                c = _pal(0.12)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * w2), int(c[1] * w2), int(c[2] * w2)))
        return per_key

    if style == "sw_rk_radar":
        # Classic green tactical sonar sweep + pinging target blips
        sweep = (phase * 1.15) % (2.0 * math.pi)
        targets = [(0.75, -0.20), (-0.85, 0.15)]
        for b_idx, kx, ky, _r, th in _RK61_KEY_GEOM:
            diff = (sweep - th) % (2.0 * math.pi)
            beam = math.exp(-diff * 1.8)
            blip = 0.0
            for tx, ty in targets:
                if math.hypot(kx - tx, ky - ty) < 0.25:
                    t_diff = (sweep - math.atan2(ty, tx)) % (2.0 * math.pi)
                    blip = max(blip, math.exp(-t_diff * 0.7))
            lvl = max(beam * 0.85, blip)
            if lvl < 0.06:
                per_key[str(b_idx)] = "#000000"
            elif blip > beam:
                per_key[str(b_idx)] = rgb_to_hex((int(255 * blip), int(90 * blip), int(40 * blip)))
            else:
                c = _pal(0.35) if palette != "rog" else (0, 255, 115)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
        return per_key

    if style == "sw_rk_outrun_drive":
        # Endless perspective synthwave magenta highway lanes scrolling under purple-gold moon
        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            if ky < -0.18:
                d_moon = math.hypot(kx, ky + 0.34)
                c = _lerp_rgb((130, 20, 255), (255, 195, 45), max(0.0, 1.0 - d_moon * 1.4))
                per_key[str(b_idx)] = rgb_to_hex(c)
            else:
                persp = 1.0 / max(0.22, ky + 0.34)
                lane = max(0.0, 1.0 - abs(math.sin(kx * persp * 1.5)) * 1.9)
                scroll = max(0.0, 1.0 - abs(math.sin(ky * 5.5 - phase * 1.5)) * 1.9)
                lvl = max(0.10, min(1.0, max(lane, scroll * 0.85)))
                c = _lerp_rgb((45, 5, 110), (255, 25, 155), lvl) if lane >= scroll else _lerp_rgb((45, 5, 110), (0, 240, 235), lvl)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
        return per_key

    if style == "sw_rk_miami_breeze":
        # Silky Miami Cyan & Flamingo Pink diagonal pastel-neon breeze waves
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            t = 0.5 + 0.5 * math.sin(col * 0.38 + row_b * 0.45 - phase * 0.75)
            c = _lerp_rgb((0, 245, 215), (255, 35, 165), t)
            bright = 0.65 + 0.35 * math.cos(col * 0.25 - phase * 0.45)
            per_key[str(b_idx)] = rgb_to_hex((int(c[0] * bright), int(c[1] * bright), int(c[2] * bright)))
        return per_key

    if style == "sw_rk_vhs_tracking":
        # Violet/Cyan retro screen with analog RGB-split horizontal VHS tracking bar
        bar_y = 4.5 - ((phase * 1.1) % 6.0)
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            d = abs(row_b - bar_y)
            if d < 0.75:
                per_key[str(b_idx)] = "#00F5FF" if (col + int(phase * 4)) % 3 == 0 else ("#FF1493" if (col + int(phase * 4)) % 3 == 1 else "#FFE666")
            else:
                bg = 0.25 + 0.25 * math.sin(col * 0.3 + phase * 0.4)
                c = _lerp_rgb((120, 15, 220), (0, 210, 235), col / 13.0)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * bg), int(c[1] * bg), int(c[2] * bg)))
        return per_key

    if style == "sw_rk_vapor_sun":
        # Classic 80s segmented synthwave sun with drifting Venetian scanlines over midnight indigo
        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            d_sun = math.hypot(kx * 0.85, ky + 0.10)
            if d_sun < 0.48:
                gap = math.sin((ky + 0.5) * 22.0 - phase * 1.4) < -0.25 and ky > -0.15
                if gap:
                    per_key[str(b_idx)] = "#160438"
                else:
                    t_sun = max(0.0, min(1.0, (ky + 0.50) / 0.85))
                    per_key[str(b_idx)] = rgb_to_hex(_lerp_rgb((255, 225, 50), (255, 20, 145), t_sun))
            else:
                shimmer = 0.35 + 0.25 * math.sin(kx * 2.5 - phase * 0.6)
                per_key[str(b_idx)] = rgb_to_hex((int(40 * shimmer), int(10 * shimmer), int(145 * shimmer)))
        return per_key

    if style == "sw_rk_arcade_carpet":
        # 90s retro neon arcade carpet pattern cycling Pink, Aqua, Laser Gold on dark ultraviolet
        palette_arc = [(255, 20, 145), (0, 245, 225), (255, 220, 40), (145, 35, 255)]
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            cell = (col * 3 + row_b * 5) % 11
            if cell in (1, 4, 8):
                ci = (cell + int(phase * 0.7)) % len(palette_arc)
                glow = 0.55 + 0.45 * math.sin(phase * 1.4 + b_idx)
                c = palette_arc[ci]
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * glow), int(c[1] * glow), int(c[2] * glow)))
            else:
                per_key[str(b_idx)] = "#14042E"
        return per_key

    if style == "sw_rk_synth_grid":
        # Flying over glowing endless Magenta & Cyan wireframe coordinate grid
        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            gx = abs(math.sin((kx + phase * 0.45) * 3.1))
            gy = abs(math.sin((ky - phase * 0.32) * 6.5))
            mx = max(0.0, 1.0 - gx * 2.2)
            my = max(0.0, 1.0 - gy * 2.2)
            if max(mx, my) < 0.08:
                per_key[str(b_idx)] = "#09021C"
            elif mx >= my:
                per_key[str(b_idx)] = rgb_to_hex((int(255 * mx), int(25 * mx), int(155 * mx)))
            else:
                per_key[str(b_idx)] = rgb_to_hex((0, int(245 * my), int(230 * my)))
        return per_key

    if style == "sw_rk_flamingo_glow":
        # Organic drifting pools of Miami Flamingo Pink and Poolside Aqua
        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            wave = 0.5 + 0.5 * math.sin(kx * 2.4 - phase * 0.7) * math.cos(ky * 4.2 + phase * 0.55)
            c = _lerp_rgb((255, 30, 155), (0, 245, 215), wave)
            lvl = 0.55 + 0.45 * wave
            per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
        return per_key

    if style == "sw_rk_neon_sign":
        # Retro Vice City diner neon sign glow with subtle electrical tube buzz flickers
        u = (phase * 0.8) % 6.0
        buzz = 0.32 if (4.10 < u < 4.28 or 4.45 < u < 4.58) else (0.85 + 0.15 * math.sin(phase * 3.2))
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            if row_b in (0, 4) or col in (0, 13):
                c = (0, 245, 230)
                per_key[str(b_idx)] = rgb_to_hex((0, int(c[1] * buzz), int(c[2] * buzz)))
            else:
                c = (255, 20, 145)
                lvl = min(1.0, buzz * (0.7 + 0.3 * math.sin(col * 0.5 + phase)))
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
        return per_key

    if style == "sw_rk_tokyo_drift":
        # Midnight neon windshield rain streaks in Hot Pink & Cyan
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            streak = 4.5 - ((phase * 1.35 + (col * 2.11) % 5.5) % 6.5)
            d = streak - row_b
            if 0.0 <= d < 2.8:
                lvl = max(0.15, 1.0 - d / 2.8)
                c = (255, 30, 165) if col % 2 == 0 else (0, 245, 230)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
            else:
                per_key[str(b_idx)] = "#000000"
        return per_key

    if style == "sw_rk_laser_prism":
        # Crisp diagonal 80s Magenta-Violet-Cyan prism beams sweeping left <-> right
        beam_x = 1.15 * math.sin(phase * 0.75)
        for b_idx, kx, ky, _r, _th in _RK61_KEY_GEOM:
            d = abs((kx - ky * 0.85) - beam_x)
            if d > 0.58:
                per_key[str(b_idx)] = "#000000"
            else:
                lvl = max(0.08, 1.0 - d / 0.58)
                t = ((kx + ky) * 0.35 - phase * 0.12) % 1.0
                c = _palette_color("vaporwave", t, pc)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
        return per_key

    if style == "sw_rk_scanner":
        pos = 6.5 + 6.5 * math.sin(phase * 0.7)
        for b_idx, col, _row_b, _dist in _RK61_KEY_META:
            d = abs(col - pos)
            if d > 3.2:
                per_key[str(b_idx)] = "#000000"
            else:
                lvl = max(0.1, 1.0 - d / 3.2)
                c = pc if palette == "mono" else _palette_color(palette, 0.85, pc)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
        return per_key

    if style == "sw_rk_matrix":
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            drop_y = 4.0 - ((phase * 1.3 + (col * 1.73) % 5.0) % 6.0)
            dist_y = drop_y - row_b
            if 0.0 <= dist_y < 0.7:
                per_key[str(b_idx)] = "#B8FFD8"
            elif 0.7 <= dist_y < 2.6:
                lvl = max(0.15, 1.0 - (dist_y - 0.7) / 2.0)
                per_key[str(b_idx)] = rgb_to_hex((0, int(235 * lvl), int(85 * lvl)))
            else:
                per_key[str(b_idx)] = "#000000"
        return per_key

    if style == "sw_rk_plasma":
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            hue = (col * 0.045 + row_b * 0.06 - phase * 0.07) % 1.0
            sat = 0.55 if palette == "pastel" else 0.95
            per_key[str(b_idx)] = rgb_to_hex(_hsv_rgb(hue, sat, 1.0))
        return per_key

    if style == "sw_rk_fire":
        for b_idx, col, row_b, _dist in _RK61_KEY_META:
            n = 0.55 + 0.45 * math.sin(phase * 1.7 + col * 1.1 - row_b * 0.9) * math.cos(phase * 0.9 - col * 0.7)
            reach = 1.6 + n * 3.1
            if reach <= row_b + 0.2:
                per_key[str(b_idx)] = "#000000"
            else:
                lvl = max(0.25, min(1.0, (reach - row_b) * 0.7))
                c = _lerp_rgb((255, 15, 5), (255, 165, 20), row_b / 4.0)
                per_key[str(b_idx)] = rgb_to_hex((int(c[0] * lvl), int(c[1] * lvl), int(c[2] * lvl)))
        return per_key

    # sw_rk_thermal: left half = CPU temp color, right half = GPU temp color
    def _temp_rgb(temp_c: int) -> Tuple[int, int, int]:
        ratio = max(0.0, min(1.0, (temp_c - 40.0) / 48.0))
        if ratio < 0.5:
            return _lerp_rgb((0, 210, 255), (255, 175, 0), ratio * 2.0)
        return _lerp_rgb((255, 175, 0), (255, 0, 45), (ratio - 0.5) * 2.0)

    c_cpu = _temp_rgb(cpu_temp)
    c_gpu = _temp_rgb(gpu_temp)
    for b_idx, col, _row_b, _dist in _RK61_KEY_META:
        per_key[str(b_idx)] = rgb_to_hex(c_cpu if col <= 6 else c_gpu)
    return per_key


def _boost_screen_rgb(r: int, g: int, b: int) -> Tuple[int, int, int]:
    """Enhances color vibrance so desktop/movie tones pop nicely on LED keys."""
    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    if v < 0.04:
        return (0, 0, 0)
    s = min(1.0, s * 1.35) if s > 0.05 else s
    v = min(1.0, max(v, v ** 0.88))
    rr, gg, bb = colorsys.hsv_to_rgb(h, s, v)
    return int(rr * 255), int(gg * 255), int(bb * 255)


def compute_rk61_screen_frame(style: str, grid_rgb_bytes: bytes) -> Dict[str, str]:
    """Maps a 16x5 RGB byte grid (240 bytes) onto all 61 RK61 keys."""
    if len(grid_rgb_bytes) < 240:
        return {str(b_idx): "#000000" for b_idx, *_ in _RK61_KEY_META}

    per_key: Dict[str, str] = {}
    if style == "sw_screen_ambient":
        # Compute dominant colorful mood across the screen (weighting colorful pixels higher than gray UI)
        wr = wg = wb = wtot = 0.0
        for idx in range(80):
            r = grid_rgb_bytes[idx * 3]
            g = grid_rgb_bytes[idx * 3 + 1]
            b = grid_rgb_bytes[idx * 3 + 2]
            _h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
            weight = (0.15 + (s ** 1.4) * 2.2) * (0.1 + v)
            wr += r * weight
            wg += g * weight
            wb += b * weight
            wtot += weight
        if wtot <= 0.001:
            mood = (0, 0, 0)
        else:
            mood = _boost_screen_rgb(int(wr / wtot), int(wg / wtot), int(wb / wtot))
        hx = rgb_to_hex(mood)
        for b_idx, *_ in _RK61_KEY_META:
            per_key[str(b_idx)] = hx
        return per_key

    # sw_screen_zones: per-key 14x5 ambient mirror mapped directly to screen coordinates
    for b_idx, col, row_b, _dist in _RK61_KEY_META:
        gx = min(15, (col * 15) // 13)
        gy = max(0, min(4, 4 - row_b))  # top of screen -> row_b=4 (numbers), bottom -> row_b=0 (spacebar)
        off = (gy * 16 + gx) * 3
        rgb = _boost_screen_rgb(grid_rgb_bytes[off], grid_rgb_bytes[off + 1], grid_rgb_bytes[off + 2])
        per_key[str(b_idx)] = rgb_to_hex(rgb)
    return per_key


class ScreenAmbientWorker(QThread):
    """Runs rk61_screen_helper.py under /usr/bin/python3 to stream XDG ScreenCast frames."""

    frame_ready = Signal(bytes)
    token_ready = Signal(str)
    status_ready = Signal(str)
    error_signal = Signal(str)

    def __init__(self, restore_token: str = "", parent=None):
        super().__init__(parent)
        self._restore_token = restore_token or ""
        self._running = True
        self._proc: Optional[subprocess.Popen] = None

    def stop(self):
        self._running = False
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
        self.wait(2000)

    def _run_windows_mss(self):
        try:
            import mss  # type: ignore
        except Exception as e:
            self.error_signal.emit(f"Install 'mss' package for Windows screen ambilight ({e})")
            return
        try:
            with mss.mss() as sct:
                mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                self.status_ready.emit("streaming")
                while self._running:
                    t0 = time.monotonic()
                    shot = sct.grab(mon)
                    mw, mh = shot.width, shot.height
                    raw_bgra = shot.bgra
                    grid = bytearray(16 * 5 * 3)
                    idx = 0
                    for gy in range(5):
                        py = min(mh - 1, int((gy + 0.5) * mh / 5.0))
                        row_off = py * mw * 4
                        for gx in range(16):
                            px = min(mw - 1, int((gx + 0.5) * mw / 16.0))
                            p = row_off + px * 4
                            grid[idx] = raw_bgra[p + 2]
                            grid[idx + 1] = raw_bgra[p + 1]
                            grid[idx + 2] = raw_bgra[p]
                            idx += 3
                    self.frame_ready.emit(bytes(grid))
                    dt = time.monotonic() - t0
                    if dt < 0.070:
                        time.sleep(0.070 - dt)
        except Exception as e:
            if self._running:
                self.error_signal.emit(f"Windows screen capture failed: {e}")

    def run(self):
        if sys.platform.startswith("win"):
            self._run_windows_mss()
            return
        base_dir = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
        helper_path = os.path.join(base_dir, "rk61_screen_helper.py")
        cmd = ["/usr/bin/python3", "-u", helper_path]
        if self._restore_token:
            cmd.extend(["--token", self._restore_token])
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        except Exception as e:
            self.error_signal.emit(f"Screen capture helper failed to start: {e}")
            return

        try:
            while self._running and self._proc and self._proc.stdout:
                line = self._proc.stdout.readline()
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    continue
                if "rgb" in msg:
                    try:
                        raw = base64.b64decode(msg["rgb"])
                        self.frame_ready.emit(raw)
                    except Exception:
                        pass
                elif "token" in msg:
                    self.token_ready.emit(str(msg["token"]))
                elif "status" in msg:
                    self.status_ready.emit(str(msg["status"]))
                elif "error" in msg and self._running:
                    self.error_signal.emit(str(msg["error"]))
                    break
        except Exception as e:
            if self._running:
                self.error_signal.emit(str(e))
        finally:
            if self._proc and self._proc.poll() is None:
                try:
                    self._proc.terminate()
                except Exception:
                    pass
