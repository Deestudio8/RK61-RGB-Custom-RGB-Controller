# RK61 RGB Studio

An open-source, cross-platform RGB controller, live audio visualizer, and screen ambilight studio for the **Royal Kludge RK61** (`SinoWealth 258A:00E1`, 61-key ANSI USB HID).

Built with **PySide6**, it unlocks smooth, non-blinking **volatile RAM streaming (`0x06 0x00`)** over USB HID Feature Reports (`0x0A`) — eliminating onboard flash wear and global strobe flickering during live music and custom software animations.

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
- **36 Audio-Reactive Modes + Beat Detection**:
  - Real-time 512-point Hann FFT 14-band analyzer (`43 Hz – 10.55 kHz`) + spectral-flux `BeatOnsetTracker`.
  - Includes Spectrum EQs, Expanding Gain Orb, Hollow Wireframe Morphs (Circle/Triangle/Rectangle), Kaleidoscope, Radar Sweep, Stickman Dancer, Ocean Sunset Horizon, and 10 **Vaporwave / Vice City** music visualizers.
  - 12 color palettes including **Live Frequency Mix (`Bass=Red, Mid=Green, Treble=Cyan`)**, **Fire & Ice**, **Vaporwave**, and **ROG Crimson/Cyan**.
- **35 Custom 61-Key Animations + 0%–200% Speed Control**: Includes GL553VD double-blink + right wave sleep signature, Fire/Matrix/Plasma/Lightning/Cyber Glitch, CPU/GPU Thermal Sync, and 10 custom **Vaporwave / Vice City** animations.
- **Live Screen Ambilight**:
  - **Linux (Wayland/PipeWire)**: XDG Desktop Portal ScreenCast + GStreamer `16×5` RGB streamer (`rk61_screen_helper.py`) with persistent `restore_token`.
  - **Windows**: Native monitor grab via `mss` downsampled to `16×5` RGB.
- **Auto-Save & USB Hot-Plug Restore**: Automatically saves active modes, palettes, gain/speed sliders, and resumes your active live mode when plugging the keyboard back in.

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
- `rk61_widget.py`: Interactive 61-key preview widget, live HID worker (`Rk61HidStreamWorker`), and controls (`Rk61RgbPanel`).
- `rk61_screen_helper.py`: Linux Wayland ScreenCast Portal + GStreamer helper.

---

## License

MIT License — see [LICENSE](LICENSE).
