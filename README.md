# RK61 RGB Studio

[![GitHub Release](https://img.shields.io/github/v/release/Deestudio8/RK61-RGB-Custom-RGB-Controller?color=ff003c&label=Release)](https://github.com/Deestudio8/RK61-RGB-Custom-RGB-Controller/releases)
[![License: MIT](https://img.shields.io/github/license/Deestudio8/RK61-RGB-Custom-RGB-Controller?color=00d4ff)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Linux%20%7C%20Windows-00e676)](#download)
[![Python](https://img.shields.io/badge/Python-3.10%2B%20%7C%20PySide6-3776AB)](#architecture)
[![GitHub Stars](https://img.shields.io/github/stars/Deestudio8/RK61-RGB-Custom-RGB-Controller?style=flat&color=ffb300)](https://github.com/Deestudio8/RK61-RGB-Custom-RGB-Controller/stargazers)

## About

An open-source, cross-platform RGB controller, live audio visualizer, typing-reactive studio, and screen ambilight suite for the **Royal Kludge RK61** (`SinoWealth 258A:00E1`, 61-key ANSI USB HID).

Built with **PySide6**, it unlocks smooth, non-blinking **volatile RAM streaming (`0x06 0x00`)** over USB HID Feature Reports (`0x0A`) — eliminating onboard flash wear and global strobe flickering during live music, typing-reactive effects, and custom software animations.

> **Companion Project:** Originally built alongside [ASUS ROG Control Center for Bazzite Linux](https://github.com/Deestudio8/Asus-GL553VD-ROG-Control-Center) and split into a standalone Linux + Windows studio.

> **Disclaimer (Vibecoded / Made with AI):** This project was vibecoded with AI assistance. It works on my setup, may have rough edges, and is provided as-is — use at your own discretion.

---

## Download

Pre-built standalone binaries for **Windows** (`RK61-RGB-Studio.exe`) and **Linux** (`RK61-RGB-Studio-linux-x86_64`) are available on the [Releases page](https://github.com/Deestudio8/RK61-RGB-Custom-RGB-Controller/releases) (latest: [v1.0.0](https://github.com/Deestudio8/RK61-RGB-Custom-RGB-Controller/releases/tag/v1.0.0)).

On Linux, mark the downloaded binary as executable before running:
```bash
chmod +x RK61-RGB-Studio-linux-x86_64
./RK61-RGB-Studio-linux-x86_64
```

---

## Features

- **Interactive 61-Key Per-Key Studio**: Click to paint any individual key, fill all keys, highlight WASD + modifiers, or snapshot any live animation frame directly into keyboard onboard flash (`mode_bit = 14`).
- **Volatile RAM Live Streaming (`0x06 0x00`)**: Sends 7×65-byte `0x0A` Feature Reports directly to keyboard RAM with balanced perceptual gamma (`1.45`) and safe USB 1.1 packet spacing (~8.3–13.5 FPS) so keystrokes never drop.
- **21 Hardware Flash Modes**: Full control over all onboard modes (`Steady`, `Breathing`, `Neon Stream`, `Sine Wave`, `Ripples Shining`, `Rotating Storm`, `Retro Snake`, `Custom`, and more), brightness (`0–5`), speed (`1–5`), sleep timer, and random-color toggle.
- **36 Audio-Reactive Modes + Beat-Driven Motion**:
  - Real-time 512-point Hann FFT 14-band analyzer (`43 Hz – 10.55 kHz`) + spectral-flux `BeatOnsetTracker` with beat-impulse kinetic physics (zero constant timer drift between beats).
  - Includes Spectrum EQs, Expanding Gain Orb, Hollow Wireframe Morphs (Circle/Triangle/Rectangle), Kaleidoscope, Radar Sweep, beat-choreographed Stickman Dancer, beat-ricocheting Synthwave Lasers, harmonic-twisting Lissajous Knot, Ocean Sunset Horizon, and 10 **Vaporwave / Vice City** music visualizers.
  - 12 color palettes including **Live Frequency Mix (`Bass=Red, Mid=Green, Treble=Cyan`)**, **Fire & Ice**, **Vaporwave**, and **ROG Crimson/Cyan**.
- **15 Interactive Key-Type & Typing-Reactive Modes** (zero extra pip deps — Linux raw `evdev`, Windows `GetAsyncKeyState`):
  - Key-Type Category Flash, Key-Type Ripple Wave, Key-Type Color Guide + Press Pulse, Key Trail Heat Fade, Typing Crosshair Lasers, WPM Typing Speed Reactor, Modifier Chord Highlight, WASD + Gamer Tactical Reactive, Typing Combo / Streak Meter (`Bksp` resets), Music + Typing Hybrid, Caps Lock & `Ctrl` Shortcut HUD, Per-App / Game Auto-Profile, Whack-a-Key Reaction Mini-Game, System Telemetry Edge Bar (CPU/GPU temps), and Pomodoro Focus Timer (`25m / 5m`).
- **35 Custom 61-Key Animations + 0%–200% Speed Control**: Includes GL553VD double-blink + right wave sleep signature, Fire/Matrix/Plasma/Lightning/Cyber Glitch, CPU/GPU Thermal Sync, and 10 custom **Vaporwave / Vice City** animations.
- **Live Screen Ambilight**:
  - **Linux (Wayland/PipeWire)**: XDG Desktop Portal ScreenCast + GStreamer `16×5` RGB streamer (`rk61_screen_helper.py`) with persistent `restore_token`.
  - **Windows**: Native monitor grab via `mss` downsampled to `16×5` RGB.
- **Auto-Save & USB Hot-Plug Restore**: Automatically saves active modes, palettes, gain/speed sliders, and resumes your active live mode when plugging the keyboard back in.
- **Exportable & Importable Color Modes**: Save custom presets locally or export/import shareable `.rk61mode.json` profiles (including per-key maps, live music/animation settings, and bundled custom animations).
- **Keyframe Animation Maker GUI**: Built-in 61-key drag-to-paint frame editor with onion skinning, shift/rainbow tools, per-frame durations, `Loop`/`Ping-Pong`, `Smooth Fade`/`Step Cut` transitions, live RK61 preview streaming, and `.rk61anim.json` export/import.

---

## Linux Quick Start

> **Note:** USB cable connection is required for HID `0x0A` feature reports (`258A:00E1`).

```bash
git clone https://github.com/Deestudio8/RK61-RGB-Custom-RGB-Controller.git
cd RK61-RGB-Custom-RGB-Controller
./install_linux.sh
```

Enable passwordless USB HID access (required for smooth live music/software animations without `pkexec` prompts):

```bash
pkexec /usr/bin/python3 ./rk61_hid.py --install-udev 258a 00e1
```

Or click **Enable Passwordless USB (udev)** directly inside the GUI.

For global Linux typing-reactive RGB (optional), click **Enable Key Input** inside the Interactive row or run:

```bash
pkexec /usr/bin/python3 ./rk61_hid.py --install-input-udev 258a 00e1
```

### Build standalone Linux executable
```bash
./build_linux.sh
```
Output executable: `dist/RK61-RGB-Studio`.

### Linux Dependencies
- Python 3.10+ & `PySide6` (`requirements.txt`)
- `parec` (PipeWire/PulseAudio monitor capture for Music Reactive)
- System `/usr/bin/python3` with `gi` (`PyGObject`) + GStreamer (`pipewiresrc`) for Wayland Screen Ambilight

---

## Windows Usage & Building `.exe`

On Windows, user-mode HID Feature Reports work without elevated drivers (`hidapi` + native Win32 `HidD_SetFeature` fallback).

### Run from source on Windows
```bat
python -m venv .venv-win
.venv-win\Scripts\activate
pip install -r requirements-windows.txt
python rk61_app.py
```

### Build standalone `RK61-RGB-Studio.exe`
```bat
build_windows.bat
```
Output executable: `dist\RK61-RGB-Studio.exe`.  
A GitHub Actions workflow is also included in [`.github/workflows/build-windows.yml`](.github/workflows/build-windows.yml) to build both `RK61-RGB-Studio.exe` (Windows) and `RK61-RGB-Studio-linux-x86_64` (Linux) automatically on GitHub runners (and publish them to GitHub Releases on `v*` tags).

---

## Architecture

- `rk61_app.py`: Cross-platform PySide6 desktop shell, config store, system tray, and hot-plug polling.
- `rk61_hid.py`: Cross-platform SinoWealth `258A:00E1` HID protocol (`build_buffers`, `build_live_frame_buffers`, Linux `hidraw`/`udev`, Windows `hidapi` + Win32 HID fallback).
- `rk61_animator.py`: 512-pt FFT spectrum engine, `BeatOnsetTracker`, `AudioSpectrumWorker`, `ScreenAmbientWorker`, and 70+ music/custom/screen animation generators.
- `rk61_widget.py`: Interactive 61-key preview widget, live HID worker (`Rk61HidStreamWorker`), saved modes & export/import, and controls (`Rk61RgbPanel`).
- `rk61_anim_editor.py`: Keyframe Animation Maker GUI (`Rk61PaintCanvas` & `Rk61AnimationMaker`).
- `rk61_interactive.py`: Cross-platform key-event listener (`KeyEventWorker`) and 15 interactive modes (`InteractiveRgbEngine`).
- `rk61_presets.py`: Color mode & custom animation schema validation, export/import serialization, and playback interpolation (`compute_user_animation_frame`).
- `rk61_screen_helper.py`: Linux Wayland ScreenCast Portal + GStreamer helper.

---

## Changelog / New Modes Log

### 2026-12-19
- **Added 15 Interactive Key-Type & Typing-Reactive Modes** (`rk61_interactive.py`, `rk61_widget.py`, `rk61_hid.py`):
  - Core key-type modes: **Key-Type Category Flash**, **Key-Type Ripple Wave**, **Key-Type Color Guide + Press Pulse**, **Key Trail Heat Fade**, **Typing Crosshair Lasers**, **WPM Typing Speed Reactor**, **Modifier Chord Highlight (`Ctrl`/`Shift`/`Alt`/`Win`)**, and **WASD + Gamer Tactical Reactive**.
  - Extra interactive modes: **Typing Combo / Streak Meter** (resets on `Bksp` / idle), **Music + Typing Hybrid** (live `music_eq_mirror` backdrop + keypress ripples), **Caps Lock & `Ctrl` Shortcut HUD** (hardware Caps LED + shortcut pair highlights), **Per-App / Game Auto-Profile** (Coding / Gaming / Browser / Default), **Whack-a-Key Reaction Mini-Game** (score bar + `ms` reaction timing), **System Telemetry Edge Bar** (live CPU/GPU temps on row 0), and **Pomodoro Focus Timer** (`25m` focus / `5m` break pulse).
  - Added optional `--install-input-udev <vid> <pid>` (`66-rk61-input.rules`) for passwordless Linux `/dev/input/event*` access; clicking keys on the preview works without elevated setup.
  - Added contextual **Reset** button and live HUD status readout (`Combo`, `CAPS`, `Profile`, `Score`/`ms`, `Focus`/`BREAK`, `WPM`).

### 2026-12-18
- **Beat-Driven Motion Overhaul (All 36 Audio-Reactive Modes)** (`rk61_animator.py`, `rk61_widget.py`):
  - Removed constant `+ 0.07` timer drift; added beat-impulse kinetic physics (`_beat_idx`, `_beat_vel`, `_latched_raw_beat`) so animations move, snap, and coast purely on beats and volume transients.
  - Upgraded **Synthwave Ricochet Lasers** (4 corner-to-corner diagonal paths snapping per beat), **Lissajous Laser Knot** (beat-locked twist ratios + orbit expansion), **Dancing Music Stickman** (4 beat-synced poses), **Trippy Morph** (switches Circle → Triangle → Box strictly per beat), **Beat Shockwave Pulse**, **Dual-Tone Beat Sweep**, **Miami Vice Palm**, **CRT Scanlines**, **Midnight Flamingo Heartbeat**, **Radar Sweep**, **Sparkle/Starlight**, and all remaining music modes.
- **Keyframe Animation Maker & Color Mode Export/Import** (`rk61_anim_editor.py`, `rk61_presets.py`, `rk61_widget.py`):
  - Added `.rk61mode.json` and `.rk61anim.json` export/import, local preset saving (`rk61_saved_modes`), interactive drag-to-paint canvas with onion skin, shift/rainbow/`Dup + Shift ▶` tools, `Loop`/`Ping-Pong`, `Smooth Fade`/`Step Cut`, and live RK61 preview streaming.
  - Fixed mouse-painted canvas edits not syncing back into the selected timeline frame (`get_frame_data()` + `_on_canvas_frame_changed`).

---

## License

MIT License — see [LICENSE](LICENSE).
