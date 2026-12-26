#!/usr/bin/python3
"""Tray indicator process for 驯龙高手.

Runs as a small GTK3/AppIndicator child process because the main application
uses GTK4. Closing the main window only hides it; quitting this tray item is
what ends the background application and restores any running keyboard effect.
"""

from __future__ import annotations

import os
import subprocess
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import AyatanaAppIndicator3 as AppIndicator  # noqa: E402
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from app_icon import APP_ICON_NAME, APP_ICON_PATH, APP_ID

APP_PATH = "/org/mrid6/GpuModeSwitch"


def call_application(method: str, parameters: GLib.Variant | None = None) -> bool:
    try:
        Gio.DBusConnection.call_sync(
            Gio.bus_get_sync(Gio.BusType.SESSION, None),
            APP_ID,
            APP_PATH,
            "org.freedesktop.Application",
            method,
            parameters,
            None,
            Gio.DBusCallFlags.NONE,
            1500,
            None,
        )
        return True
    except GLib.Error:
        return False


def activate_app() -> bool:
    return call_application("Activate", GLib.Variant("(a{sv})", ({},)))


def quit_app() -> bool:
    try:
        Gio.DBusConnection.call_sync(
            Gio.bus_get_sync(Gio.BusType.SESSION, None),
            APP_ID,
            APP_PATH,
            "org.freedesktop.Application",
            "ActivateAction",
            GLib.Variant("(sava{sv})", ("quit", [], {})),
            None,
            Gio.DBusCallFlags.NONE,
            1500,
            None,
        )
        return True
    except GLib.Error:
        return False


def main() -> int:
    connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    reply = connection.call_sync(
        "org.freedesktop.DBus", "/org/freedesktop/DBus",
        "org.freedesktop.DBus", "NameHasOwner", GLib.Variant("(s)", (APP_ID,)),
        GLib.VariantType.new("(b)"), Gio.DBusCallFlags.NONE, 1500, None,
    )
    if not reply.unpack()[0]:
        # A standalone launcher must start the application, which owns its
        # tray child. Never leave an orphan indicator without a main app.
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gpu-mode-switch.py")
        subprocess.Popen([sys.executable, script])
        return 0
    if not Gtk.init_check(sys.argv)[0]:
        print("无法连接图形显示，托盘未启动。", file=sys.stderr)
        return 1

    # Prefer the installed theme icon so Plasma can render it at any panel
    # size; fall back to long.svg beside the app when run from source.
    candidates = (
        os.path.join(
            os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share")),
            "icons", "hicolor", "scalable", "apps", APP_ICON_NAME + ".svg",
        ),
        os.path.join("/usr/share/icons/hicolor/scalable/apps", APP_ICON_NAME + ".svg"),
    )
    indicator_icon = (APP_ICON_NAME if any(os.path.isfile(path) for path in candidates)
                      else APP_ICON_PATH)
    indicator = AppIndicator.Indicator.new(
        APP_ICON_NAME,
        indicator_icon,
        AppIndicator.IndicatorCategory.APPLICATION_STATUS,
    )
    indicator.set_title("驯龙高手")
    indicator.set_status(AppIndicator.IndicatorStatus.ACTIVE)

    # Exit the tray helper if the background application disappears, so no
    # stale indicator is left behind after a crash or external exit.
    def on_app_appeared(*_args):
        pass

    def on_app_vanished(*_args):
        Gtk.main_quit()

    Gio.bus_watch_name(
        Gio.BusType.SESSION,
        APP_ID,
        Gio.BusNameWatcherFlags.NONE,
        on_app_appeared,
        on_app_vanished,
    )

    menu = Gtk.Menu()
    open_item = Gtk.MenuItem(label="打开驯龙高手")
    open_item.connect("activate", lambda _item: activate_app())
    menu.append(open_item)

    quit_item = Gtk.MenuItem(label="退出驯龙高手（停止灯效并恢复）")
    quit_item.connect("activate", lambda _item: quit_app())
    menu.append(quit_item)

    menu.show_all()
    indicator.set_menu(menu)

    def ready():
        try:
            print("READY", flush=True)
        except BrokenPipeError:
            Gtk.main_quit()
        return False

    GLib.idle_add(ready)
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
