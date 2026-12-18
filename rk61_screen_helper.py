#!/usr/bin/env python3
"""
Wayland / XDG Desktop Portal ScreenCast helper for ASUS ROG Control Center.
Runs under system Python 3 (with gi/Gst + dbus) and streams 16x5 RGB screen samples
as base64 JSON lines over stdout at ~10 FPS for keyboard ambient lighting.
"""

import argparse
import base64
import json
import os
import signal
import sys

import dbus
from dbus.mainloop.glib import DBusGMainLoop
import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst


PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SCREENCAST_IFACE = "org.freedesktop.portal.ScreenCast"
REQUEST_IFACE = "org.freedesktop.portal.Request"


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


class ScreenCastStreamer:
    def __init__(self, restore_token: str = ""):
        DBusGMainLoop(set_as_default=True)
        Gst.init(None)

        self.bus = dbus.SessionBus()
        self.portal = self.bus.get_object(PORTAL_BUS, PORTAL_PATH)
        self.sc = dbus.Interface(self.portal, SCREENCAST_IFACE)
        self.loop = GLib.MainLoop()

        self.sender = self.bus.get_unique_name()[1:].replace(".", "_")
        self.req_seq = 0
        self.restore_token = restore_token
        self.session_handle = None
        self.pw_fd = None
        self.pipeline = None

    def _next_token(self, prefix: str) -> str:
        self.req_seq += 1
        return f"rog_{prefix}_{os.getpid()}_{self.req_seq}"

    def _call_with_response(self, fn, *args, callback):
        token = self._next_token("req")
        req_path = f"/org/freedesktop/portal/desktop/request/{self.sender}/{token}"
        # Append/update handle_token inside last dict arg
        options = dict(args[-1]) if isinstance(args[-1], dict) else {}
        options["handle_token"] = token
        call_args = list(args[:-1]) + [dbus.Dictionary(options, signature="sv")]

        sig_match = None

        def on_response(code, results):
            if sig_match is not None:
                sig_match.remove()
            callback(int(code), results)

        sig_match = self.bus.add_signal_receiver(
            on_response,
            signal_name="Response",
            dbus_interface=REQUEST_IFACE,
            bus_name=PORTAL_BUS,
            path=req_path,
        )
        fn(*call_args)

    def start(self):
        sess_token = self._next_token("sess")
        self._call_with_response(
            self.sc.CreateSession,
            {"session_handle_token": sess_token},
            callback=self._on_session_created,
        )
        self.loop.run()

    def _on_session_created(self, code, results):
        if code != 0:
            emit({"error": f"ScreenCast CreateSession rejected (code {code})"})
            self.stop()
            return
        self.session_handle = str(results["session_handle"])
        opts = {
            "types": dbus.UInt32(1),       # Monitor
            "multiple": dbus.Boolean(False),
            "persist_mode": dbus.UInt32(2), # Persist while app runs / token valid
        }
        if self.restore_token:
            opts["restore_token"] = self.restore_token
        self._call_with_response(
            self.sc.SelectSources,
            self.session_handle,
            opts,
            callback=self._on_sources_selected,
        )

    def _on_sources_selected(self, code, _results):
        if code != 0:
            emit({"error": f"ScreenCast source selection rejected (code {code})"})
            self.stop()
            return
        self._call_with_response(
            self.sc.Start,
            self.session_handle,
            "",
            {},
            callback=self._on_started,
        )

    def _on_started(self, code, results):
        if code != 0:
            emit({"error": "Screen sharing permission was cancelled or denied."})
            self.stop()
            return

        new_token = str(results.get("restore_token", ""))
        if new_token:
            emit({"token": new_token})

        streams = results.get("streams", [])
        if not streams:
            emit({"error": "No screen stream returned by desktop portal."})
            self.stop()
            return

        node_id = int(streams[0][0])
        fd_obj = self.sc.OpenPipeWireRemote(self.session_handle, dbus.Dictionary({}, signature="sv"))
        self.pw_fd = fd_obj.take()

        pipe_desc = (
            f"pipewiresrc fd={self.pw_fd} path={node_id} do-timestamp=true ! "
            "videorate ! video/x-raw,framerate=14/1 ! "
            "videoconvert ! videoscale ! "
            "video/x-raw,format=RGB,width=16,height=5 ! "
            "appsink name=sink emit-signals=true max-buffers=1 drop=true sync=false"
        )
        self.pipeline = Gst.parse_launch(pipe_desc)
        sink = self.pipeline.get_by_name("sink")
        sink.connect("new-sample", self._on_new_sample)

        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self._on_gst_error)
        bus.connect("message::eos", lambda *_: self.stop())

        self.pipeline.set_state(Gst.State.PLAYING)
        emit({"status": "streaming"})

    def _on_new_sample(self, sink):
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK
        buf = sample.get_buffer()
        ok, map_info = buf.map(Gst.MapFlags.READ)
        if ok:
            try:
                raw = bytes(map_info.data)
                if len(raw) >= 240:  # 16 * 5 * 3 bytes (stride 48)
                    emit({"rgb": base64.b64encode(raw[:240]).decode("ascii")})
            finally:
                buf.unmap(map_info)
        return Gst.FlowReturn.OK

    def _on_gst_error(self, _bus, msg):
        err, _dbg = msg.parse_error()
        emit({"error": f"Screen stream error: {err}"})
        self.stop()

    def stop(self):
        if self.pipeline is not None:
            self.pipeline.set_state(Gst.State.NULL)
            self.pipeline = None
        if self.pw_fd is not None:
            try:
                os.close(self.pw_fd)
            except Exception:
                pass
            self.pw_fd = None
        if self.loop.is_running():
            self.loop.quit()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--token", default="", help="Optional XDG ScreenCast restore_token")
    args = parser.parse_args()

    streamer = ScreenCastStreamer(restore_token=args.token)
    signal.signal(signal.SIGTERM, lambda *_: streamer.stop())
    signal.signal(signal.SIGINT, lambda *_: streamer.stop())
    try:
        streamer.start()
    except Exception as e:
        emit({"error": str(e)})
        sys.exit(1)


if __name__ == "__main__":
    main()
