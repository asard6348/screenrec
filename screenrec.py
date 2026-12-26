#!/usr/bin/env python3
import fcntl
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from gi.repository import Gio, GLib

OUT_DIR = Path.home() / "Videos"
PIDFILE = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "screenrec.pid"
RECORD_MIC = False
RECORD_SYSTEM = True
FPS = 30
# "mkv" or "mp4"
# WARNING: with "mp4", a crash, power loss or forced kill can leave the file unplayable.
FORMAT = "mkv"

DEST = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
SC = "org.freedesktop.portal.ScreenCast"
WATCHER = "org.kde.StatusNotifierWatcher"
MUXERS = {"mp4": "mp4mux", "mkv": "matroskamux"}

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
state = {"proc": None, "abort": False, "stopping": False}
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
    proc = state["proc"]
    if not proc or proc.poll() is not None or state["stopping"]:
        return
    state["stopping"] = True
    proc.send_signal(signal.SIGINT)
    GLib.timeout_add_seconds(5, escalate, proc, signal.SIGINT)


def escalate(proc, sig):
    if proc.poll() is None:
        proc.send_signal(sig)
        if sig == signal.SIGINT:
            GLib.timeout_add_seconds(5, escalate, proc, signal.SIGKILL)
    return GLib.SOURCE_REMOVE


def on_signal():
    if state["proc"]:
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


def build_pipeline(fd, node, out):
    args = ["gst-launch-1.0", "-e",
            MUXERS[FORMAT], "name=mux", "!", "filesink", f"location={out}",
            "pipewiresrc", f"fd={fd}", f"path={node}", "do-timestamp=true", "!",
            "queue", "max-size-time=3000000000", "!",
            "videoconvert", "!",
            "compositor", "name=comp", "background=black",
            f"latency={1000000000 // FPS * 3}", "!",
            f"video/x-raw,framerate={FPS}/1", "!", "videoconvert", "!",
            "videoscale", "!",
            "video/x-raw,format=I420,width=(int)[2,16384,2],height=(int)[2,16384,2]", "!",
            "x264enc", "speed-preset=veryfast", "tune=zerolatency",
            "pass=quant", "quantizer=22", "!",
            "queue", "!", "mux."]

    tail = ["audio/x-raw,rate=48000,channels=2", "!", "queue", "!", "mix."]
    sources = []
    if RECORD_MIC:
        sources.append(["pipewiresrc", "do-timestamp=true", "!", "audio/x-raw", "!",
                        "audioconvert", "!", "audioresample", "!", *tail])
    if RECORD_SYSTEM:
        sources.append(["pipewiresrc",
                        'stream-properties="props,stream.capture.sink=true"',
                        "do-timestamp=true", "!", "audio/x-raw", "!",
                        "audioconvert", "!", "audioresample", "!", *tail])
    if sources:
        encoder = (["voaacenc", "bitrate=128000"] if FORMAT == "mp4"
                   else ["opusenc", "bitrate=128000"])
        args += ["audiomixer", "name=mix", "latency=200000000", "!",
                 "audio/x-raw,channels=2", "!", "audioconvert", "!", *encoder, "!",
                 "queue", "!", "mux."]
        for source in sources:
            args += source
    return args


def main():
    if FORMAT not in MUXERS:
        raise SystemExit(f"unknown FORMAT: {FORMAT}")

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

        proc = subprocess.Popen(build_pipeline(fd, node, out),
                                pass_fds=(fd,), start_new_session=True)
        state["proc"] = proc
        start_tray(stop_recording)
        print(f"recording -> {out}")

        def poll():
            if proc.poll() is not None:
                loop.quit()
                return GLib.SOURCE_REMOVE
            return GLib.SOURCE_CONTINUE

        GLib.timeout_add(500, poll)
        loop.run()
        proc.wait()
        if proc.returncode != 0:
            raise SystemExit(f"gst-launch exited with {proc.returncode}")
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
