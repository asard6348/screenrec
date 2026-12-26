#!/usr/bin/env python3
import fcntl
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gio, GLib, Gst

os.environ.setdefault("GST_DEBUG", "2")
Gst.init(None)

OUT_DIR = Path.home() / "Videos"
PIDFILE = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "screenrec.pid"
RECORD_MIC = False
RECORD_SYSTEM = True
FPS = 30
VIDEO_QUALITY = "high"  # "low", "medium", "high" or "best"; higher means bigger files
# True keeps colored text sharp, but browsers and many phones cannot play the video
FULL_COLOR = True
ENCODER_PRESET = "superfast"  # "ultrafast" if laggy, "veryfast" or "faster" for smaller files
AUDIO_BITRATE = 160  # kbit/s
LOG = Path.home() / ".cache" / "screenrec.log"  # output of the last recording
# "mkv" or "mp4"
# WARNING: with "mp4", a crash, power loss or forced kill can leave the file unplayable.
FORMAT = "mkv"

DEST = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
SC = "org.freedesktop.portal.ScreenCast"
WATCHER = "org.kde.StatusNotifierWatcher"
MUXERS = {"mp4": "mp4mux", "mkv": "matroskamux"}
QUANTIZERS = {"low": 28, "medium": 23, "high": 18, "best": 12}  # lower is sharper

SNI_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="WindowId" type="u" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="OverlayIconName" type="s" access="read"/>
    <property name="OverlayIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="AttentionIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionMovieName" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="ContextMenu">
      <arg type="i" name="x" direction="in"/>
      <arg type="i" name="y" direction="in"/>
    </method>
    <method name="Activate">
      <arg type="i" name="x" direction="in"/>
      <arg type="i" name="y" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg type="i" name="x" direction="in"/>
      <arg type="i" name="y" direction="in"/>
    </method>
    <method name="Scroll">
      <arg type="i" name="delta" direction="in"/>
      <arg type="s" name="orientation" direction="in"/>
    </method>
  </interface>
</node>
"""

bus = Gio.bus_get_sync(Gio.BusType.SESSION)
loop = GLib.MainLoop()
sender = bus.get_unique_name()[1:].replace(".", "_")
state = {"abort": False, "stop": None}
counter = 0


def lock_or_stop():
    """Return the held lock file, or stop the running instance and return None."""
    lock = open(PIDFILE, "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.seek(0)
        try:
            os.kill(int(lock.read()), signal.SIGINT)
        except (ValueError, ProcessLookupError):
            pass
        lock.close()
        return None
    return lock


def stop_recording():
    if state["stop"]:
        state["stop"]()


def on_signal():
    if state["stop"]:
        stop_recording()
    else:
        state["abort"] = True
        loop.quit()
    return GLib.SOURCE_CONTINUE


def start_tray(on_stop):
    node = Gio.DBusNodeInfo.new_for_xml(SNI_XML)
    props = {
        "Category": GLib.Variant("s", "ApplicationStatus"),
        "Id": GLib.Variant("s", "screenrec"),
        "Title": GLib.Variant("s", "Screen recording"),
        "Status": GLib.Variant("s", "NeedsAttention"),
        "WindowId": GLib.Variant("u", 0),
        "IconName": GLib.Variant("s", "media-record"),
        "IconPixmap": GLib.Variant("a(iiay)", []),
        "OverlayIconName": GLib.Variant("s", ""),
        "OverlayIconPixmap": GLib.Variant("a(iiay)", []),
        "AttentionIconName": GLib.Variant("s", "media-record"),
        "AttentionIconPixmap": GLib.Variant("a(iiay)", []),
        "AttentionMovieName": GLib.Variant("s", ""),
        "ToolTip": GLib.Variant("(sa(iiay)ss)", (
            "media-record", [], "Screen recording", "Click to stop and save")),
        "ItemIsMenu": GLib.Variant("b", False),
        "Menu": GLib.Variant("o", "/NO_DBUSMENU"),
    }

    def on_call(_c, _s, _p, _i, method, _params, invocation):
        if method in ("Activate", "ContextMenu"):
            on_stop()
        invocation.return_value(None)

    def on_get(_c, _s, _p, _i, name):
        return props.get(name)

    bus.register_object("/StatusNotifierItem", node.interfaces[0],
                        on_call, on_get, None)

    def acquired(_conn, name):
        bus.call(WATCHER, "/StatusNotifierWatcher", WATCHER,
                 "RegisterStatusNotifierItem", GLib.Variant("(s)", (name,)),
                 None, Gio.DBusCallFlags.NONE, -1, None, None, None)

    Gio.bus_own_name_on_connection(
        bus, f"org.kde.StatusNotifierItem-{os.getpid()}-1",
        Gio.BusNameOwnerFlags.NONE, acquired, None)


def portal_request(iface, method, sig, args, options):
    global counter
    counter += 1
    token = f"rec{os.getpid()}_{counter}"
    options = {**options, "handle_token": GLib.Variant("s", token)}
    req_path = f"{PATH}/request/{sender}/{token}"
    result = {}

    def on_response(_c, _s, _o, _i, _sig, params):
        result["code"], result["data"] = params.unpack()
        loop.quit()

    sub = bus.signal_subscribe(
        DEST, "org.freedesktop.portal.Request", "Response", req_path,
        None, Gio.DBusSignalFlags.NONE, on_response)
    try:
        params = GLib.Variant(sig, (*args, options))
        bus.call_sync(DEST, PATH, iface, method, params, None,
                      Gio.DBusCallFlags.NONE, -1, None)
        loop.run()
    finally:
        bus.signal_unsubscribe(sub)
    if state["abort"] or "code" not in result:
        raise SystemExit("aborted")
    if result["code"] != 0:
        raise SystemExit("cancelled" if result["code"] == 1 else "portal error")
    return result["data"]


def start_portal():
    data = portal_request(SC, "CreateSession", "(a{sv})", (), {
        "session_handle_token": GLib.Variant("s", f"rec{os.getpid()}")})
    session = data["session_handle"]

    portal_request(SC, "SelectSources", "(oa{sv})", (session,), {
        "types": GLib.Variant("u", 1 | 2 | 4),
        "multiple": GLib.Variant("b", False),
        "cursor_mode": GLib.Variant("u", 2),
        "persist_mode": GLib.Variant("u", 0),
    })

    data = portal_request(SC, "Start", "(osa{sv})", (session, ""), {})
    node = data["streams"][0][0]

    reply, fds = bus.call_with_unix_fd_list_sync(
        DEST, PATH, SC, "OpenPipeWireRemote",
        GLib.Variant("(oa{sv})", (session, {})), GLib.VariantType("(h)"),
        Gio.DBusCallFlags.NONE, -1, None, None)
    fd = fds.get(reply.unpack()[0])
    return session, node, fd


def pactl(cmd):
    try:
        return subprocess.check_output(["pactl", cmd], text=True).strip()
    except Exception:
        return None


def build_pipeline(fd, node, out):
    pixels = "Y444" if FULL_COLOR else "I420"
    args = [MUXERS[FORMAT], "name=mux", "!", "filesink", f"location={out}", "buffer-mode=unbuffered",
            "pipewiresrc", f"fd={fd}", f"path={node}", "do-timestamp=true", "!",
            "queue", "name=in_video",
            "max-size-buffers=8", "max-size-bytes=0", "max-size-time=0", "!",
            "videocrop", "name=crop", "!",
            "videoconvert", "n-threads=0", "!", f"video/x-raw,format={pixels}", "!",
            "compositor", "name=comp", "background=black",
            f"latency={1000000000 // FPS * 3}", "!",
            f"video/x-raw,format={pixels},framerate={FPS}/1", "!",
            "queue", "max-size-buffers=8", "max-size-bytes=0", "max-size-time=0", "!",
            "x264enc", f"speed-preset={ENCODER_PRESET}", "tune=zerolatency",
            "pass=quant", f"quantizer={QUANTIZERS[VIDEO_QUALITY]}", "!",
            "h264parse", "!", "queue", "!", "mux."]

    def tail(name):
        return ["audio/x-raw,rate=48000,channels=2", "!",
                "queue", f"name=in_{name}", "!", "mix."]

    sources = []
    if RECORD_MIC:
        sources.append(["pipewiresrc", "do-timestamp=true", "!", "audio/x-raw", "!",
                        "audioconvert", "!", "audioresample", "!", *tail("mic")])
    sink = pactl("get-default-sink") if RECORD_SYSTEM else None
    if sink:
        sources.append(["pipewiresrc", f"target-object={sink}",
                        'stream-properties="props,stream.capture.sink=true"',
                        "do-timestamp=true", "!", "audio/x-raw", "!",
                        "audioconvert", "!", "audioresample", "!", *tail("system")])
    if sources:
        encoder = (["voaacenc" if FORMAT == "mp4" else "opusenc",
                    f"bitrate={AUDIO_BITRATE * 1000}"])
        args += ["audiomixer", "name=mix", "latency=200000000", "!",
                 "audio/x-raw,channels=2", "!", "audioconvert", "!", *encoder, "!",
                 "queue", "!", "mux."]
        for source in sources:
            args += source
    return args


def record(args):
    """Run the pipeline until stopped. Return buffers received per input."""
    pipeline = Gst.parse_launchv(args)
    # a PipeWire stream clock can stand still and stall the mixers
    pipeline.use_clock(Gst.SystemClock.obtain())

    def fit_size(_pad, info):
        event = info.get_event()
        if event.type == Gst.EventType.CAPS:
            size = event.parse_caps().get_structure(0)
            width, height = size.get_value("width"), size.get_value("height")
            print(f"capture size: {width}x{height}", file=sys.stderr, flush=True)
            if not FULL_COLOR:  # 4:2:0 needs even sizes: trim a pixel, don't rescale
                crop.set_property("right", width % 2)
                crop.set_property("bottom", height % 2)
        return Gst.PadProbeReturn.OK

    crop = pipeline.get_by_name("crop")
    crop.get_static_pad("sink").add_probe(Gst.PadProbeType.EVENT_DOWNSTREAM, fit_size)

    pads, counts = [], {}
    for name in ("video", "system", "mic"):
        queue = pipeline.get_by_name(f"in_{name}")
        if not queue:
            continue
        pad = queue.get_static_pad("sink")
        pads.append(pad)
        counts[name] = 0

        def count(_pad, _info, key=name):
            counts[key] += 1
            return Gst.PadProbeReturn.OK

        pad.add_probe(Gst.PadProbeType.BUFFER, count)

    errors = []
    stopping = False

    def give_up():
        errors.append("could not finish the file in time")
        loop.quit()
        return GLib.SOURCE_REMOVE

    def stop():
        nonlocal stopping
        if stopping:
            return
        stopping = True
        # end each input here, so a source that is stuck cannot block saving
        for pad in pads:
            threading.Thread(target=pad.send_event, args=(Gst.Event.new_eos(),),
                             daemon=True).start()
        GLib.timeout_add_seconds(10, give_up)

    def on_message(_bus, message):
        if message.type == Gst.MessageType.EOS:
            loop.quit()
        elif message.type == Gst.MessageType.ERROR:
            error, debug = message.parse_error()
            print(error.message, debug, file=sys.stderr)
            errors.append(error.message)
            stop()

    messages = pipeline.get_bus()
    messages.add_signal_watch()
    messages.connect("message", on_message)
    pipeline.set_state(Gst.State.PLAYING)
    state["stop"] = stop
    start_tray(stop_recording)
    loop.run()
    state["stop"] = None

    print("buffers received:", counts, file=sys.stderr, flush=True)
    signal.alarm(5)  # kill the process if shutting down hangs
    pipeline.set_state(Gst.State.NULL)
    signal.alarm(0)
    if errors:
        raise RuntimeError(errors[0])
    return counts


def main():
    if FORMAT not in MUXERS:
        raise SystemExit(f"unknown FORMAT: {FORMAT}")
    if VIDEO_QUALITY not in QUANTIZERS:
        raise SystemExit(f"unknown VIDEO_QUALITY: {VIDEO_QUALITY}")

    lock = lock_or_stop()
    if not lock:
        return

    GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGINT, on_signal)
    GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGTERM, on_signal)
    lock.truncate(0)
    lock.write(str(os.getpid()))
    lock.flush()

    session = fd = None
    try:
        session, node, fd = start_portal()
        # stop if sharing is ended from the desktop's own indicator
        bus.signal_subscribe(DEST, "org.freedesktop.portal.Session", "Closed",
                             session, None, Gio.DBusSignalFlags.NONE,
                             lambda *_: on_signal())
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        out = OUT_DIR / f"rec-{time.strftime('%Y%m%d-%H%M%S')}.{FORMAT}"

        args = build_pipeline(fd, node, out)
        LOG.parent.mkdir(parents=True, exist_ok=True)
        print(f"recording -> {out}", flush=True)
        terminal = os.dup(2)
        with open(LOG, "w") as log:
            os.dup2(log.fileno(), 2)  # GStreamer warnings go to the log
            try:
                print(*args, file=sys.stderr, flush=True)
                counts = record(args)
            except (RuntimeError, GLib.Error) as e:
                print(e, file=sys.stderr, flush=True)
                raise SystemExit(f"recording failed: {e}, see {LOG}")
            finally:
                os.dup2(terminal, 2)
                os.close(terminal)
        silent = [name for name, n in counts.items() if not n]
        if silent:
            raise SystemExit(f"nothing received from: {', '.join(silent)}, see {LOG}")
        print(f"saved {out}")
    finally:
        if fd is not None:
            os.close(fd)
        if session:
            try:
                bus.call_sync(DEST, session, "org.freedesktop.portal.Session",
                              "Close", None, None, Gio.DBusCallFlags.NONE, -1, None)
            except GLib.Error:
                pass
        lock.close()


if __name__ == "__main__":
    try:
        main()
    except SystemExit as e:
        if e.code not in (None, 0):
            print(e.code, file=sys.stderr)
            sys.exit(1)
