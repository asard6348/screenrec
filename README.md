# screenrec

A minimal screen recorder for Linux using XDG Desktop Portal, PipeWire and GStreamer.

## Requirements

- Linux with PipeWire and a desktop portal that supports ScreenCast
- Python 3.8+ with PyGObject
- GStreamer with the PipeWire, base, good, bad and ugly plugins
- `pactl` (for system audio)

On Debian or Ubuntu:

```sh
sudo apt install python3-gi gstreamer1.0-tools gstreamer1.0-pipewire \
  gstreamer1.0-plugins-{base,good,bad,ugly} pulseaudio-utils
```

## Usage

```sh
python3 screenrec.py
```

Pick a screen or window to start recording. To stop, click the tray icon or run the script again. GNOME needs an AppIndicator extension to show the icon.

Recordings are saved to `~/Videos` as `.mkv` files.

## Settings

Edit these at the top of `screenrec.py`:

| Setting         | Default    | Description         |
|-----------------|------------|---------------------|
| `OUT_DIR`       | `~/Videos` | Output folder       |
| `RECORD_MIC`    | `False`    | Record microphone   |
| `RECORD_SYSTEM` | `True`     | Record system audio |
| `FPS`           | `30`       | Frame rate          |
