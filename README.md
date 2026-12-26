# screenrec

A minimal screen recorder for Linux using XDG Desktop Portal, PipeWire and GStreamer. Made mainly for Wayland. Records system audio in stereo.

## Requirements

A PipeWire desktop with a ScreenCast portal. On Debian or Ubuntu:

```sh
sudo apt install python3-gi gir1.2-gstreamer-1.0 gstreamer1.0-pipewire \
  gstreamer1.0-plugins-{base,good,bad,ugly} pulseaudio-utils
```

## Usage

It is recommended to bind it to a system keyboard shortcut:

```sh
python3 /path/to/screenrec.py
```

Press the shortcut, then pick a screen or window. Press it again (or click the tray icon) to stop. GNOME needs an AppIndicator extension to show the icon.

Recordings are saved to `~/Videos`. If one fails, check `~/.cache/screenrec.log`.

## Settings

Edit these at the top of `screenrec.py`:

| Setting | Default | Description |
|---|---|---|
| `OUT_DIR` | `~/Videos` | Output folder |
| `RECORD_MIC` | `False` | Record microphone |
| `RECORD_SYSTEM` | `True` | Record system audio |
| `FPS` | `30` | Frame rate |
| `VIDEO_QUALITY` | `"high"` | `"low"`, `"medium"`, `"high"` or `"best"` |
| `FULL_COLOR` | `True` | Sharper colored text, less compatible |
| `ENCODER_PRESET` | `"superfast"` | x264 speed preset |
| `AUDIO_BITRATE` | `160` | Audio bitrate in kbit/s |
| `FORMAT` | `"mkv"` | `"mkv"` or `"mp4"` |

Set `FULL_COLOR = False` if you want to share videos to browsers or phones.

**Warning:** with `mp4`, a crash, power loss or forced kill can leave the file unplayable.
