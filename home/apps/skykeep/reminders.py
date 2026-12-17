"""Wayle's watch command. Only the count leaves this process."""

import datetime
import json
import os
import time

from gi.repository import Gio, GLib

NAME = "io.github.yashwanthkamireddi.Skykeep.Today"
PATH = "/" + NAME.replace(".", "/")


def watch():
    proxy = Gio.DBusProxy.new_for_bus_sync(
        Gio.BusType.SESSION,
        Gio.DBusProxyFlags.DO_NOT_AUTO_START | Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES,
        None, NAME, PATH, NAME + "1", None,
    )

    def refresh(*_):
        count = 0
        if proxy.get_name_owner():
            try:
                reply = proxy.call_sync(
                    "RemindersToday", None, Gio.DBusCallFlags.NONE, 5000, None
                )
                count = len(json.loads(reply.unpack()[0]))
            except (GLib.Error, ValueError, TypeError):
                # A closing or unavailable library shouldn't leave a stale count.
                pass
        print(count, flush=True)

    def changed(_proxy, _sender, signal, args):
        if signal == "Changed" and "reminders" in args.unpack()[0]:
            refresh()

    proxy.connect("notify::g-name-owner", refresh)
    proxy.connect("g-signal", changed)

    # A new day changes Today without an edit. A wall-clock timer also
    # expires across suspend, and local midnight accounts for DST.
    clock = os.timerfd_create(time.CLOCK_REALTIME)

    def arm():
        tomorrow = datetime.date.today() + datetime.timedelta(days=1)
        midnight = datetime.datetime.combine(tomorrow, datetime.time())
        os.timerfd_settime(clock, flags=os.TFD_TIMER_ABSTIME, initial=midnight.timestamp())

    def rollover(fd, _condition):
        os.read(fd, 8)
        arm()
        refresh()
        return True

    GLib.io_add_watch(clock, GLib.PRIORITY_DEFAULT, GLib.IO_IN, rollover)
    arm()
    refresh()
    GLib.MainLoop().run()


if __name__ == "__main__":
    watch()
