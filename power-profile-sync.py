#!/usr/bin/python3
"""Follow MRID6 firmware state without imposing a saved desktop power policy."""

from pathlib import Path
import sys
import time

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

PPD_NAME = "net.hadess.PowerProfiles"
PPD_PATH = "/net/hadess/PowerProfiles"
PPD_IFACE = "net.hadess.PowerProfiles"
UPOWER_PPD_NAME = "org.freedesktop.UPower.PowerProfiles"
UPOWER_PPD_PATH = "/org/freedesktop/UPower/PowerProfiles"
UPOWER_PPD_IFACE = "org.freedesktop.UPower.PowerProfiles"
PROPERTIES_IFACE = "org.freedesktop.DBus.Properties"
PLATFORM_PATH = Path("/sys/firmware/acpi/platform_profile")
FIRMWARE_PROFILES = {
    "low-power": "power-saver",
    "balanced": "balanced",
    "performance": "performance",
}
SETTLE_SECONDS = 2.0


def log(message):
    print(f"mrid6-power-profile-sync: {message}", flush=True)


class ProfileSync:
    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        self.loop = GLib.MainLoop()
        self.observed_state = None
        self.stable_since = 0.0
        self.attempted_state = None
        self.read_error = None
        self.bus.signal_subscribe(
            "org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
            "/org/freedesktop/DBus", PPD_NAME, Gio.DBusSignalFlags.NONE,
            self._daemon_changed,
        )
        GLib.timeout_add(500, self._tick)

    def _daemon_changed(self, _bus, _sender, _path, _iface, _signal, _parameters, _data=None):
        self.observed_state = None
        self.attempted_state = None
        log("Power Profiles service owner changed; observing firmware again")

    def _get_profile(self):
        for name, path, iface in (
            (PPD_NAME, PPD_PATH, PPD_IFACE),
            (UPOWER_PPD_NAME, UPOWER_PPD_PATH, UPOWER_PPD_IFACE),
        ):
            try:
                reply = self.bus.call_sync(
                    name, path, PROPERTIES_IFACE, "Get",
                    GLib.Variant("(ss)", (iface, "ActiveProfile")),
                    GLib.VariantType.new("(v)"), Gio.DBusCallFlags.NONE, 3000, None,
                )
                value = reply.unpack()[0]
                return value.unpack() if hasattr(value, "unpack") else value
            except GLib.Error as error:
                last_error = error
        raise last_error

    def _get_platform_profile(self):
        return PLATFORM_PATH.read_text().strip()

    def _read_state(self):
        # A desktop request or a hotkey may be in flight during the D-Bus read.
        # Discard a sample if the firmware changed across that read.
        before = self._get_platform_profile()
        profile = self._get_profile()
        firmware = self._get_platform_profile()
        return (profile, firmware) if before == firmware else None

    def _set_profile(self, profile):
        last_error = None
        for name, path, iface in (
            (PPD_NAME, PPD_PATH, PPD_IFACE),
            (UPOWER_PPD_NAME, UPOWER_PPD_PATH, UPOWER_PPD_IFACE),
        ):
            try:
                self.bus.call_sync(
                    name, path, PROPERTIES_IFACE, "Set",
                    GLib.Variant("(ssv)", (iface, "ActiveProfile", GLib.Variant("s", profile))),
                    None, Gio.DBusCallFlags.NONE, 5000, None,
                )
                return
            except GLib.Error as error:
                last_error = error
                # Only a missing older/newer interface falls back; a denied or
                # failed write on the active service must not be sent twice.
                if "UnknownMethod" not in str(error) and "UnknownInterface" not in str(error) and "ServiceUnknown" not in str(error):
                    raise
        raise last_error

    def _sync_display(self, state):
        try:
            # Never execute a delayed decision based on a superseded sample.
            if self._read_state() != state:
                self.observed_state = None
                return
            profile, firmware = state
            target = FIRMWARE_PROFILES[firmware]
            log(f"following firmware: firmware={firmware}, desktop={profile} -> {target}")
            # PPD has no public cache-only setter. Its normal setter may write
            # the *same current firmware mode* and align CPU policy as well.
            # Never select an intermediate mode or restore an earlier request.
            self._set_profile(target)
            actual = self._read_state()
            if actual and actual[0] == FIRMWARE_PROFILES.get(actual[1]):
                log(f"synchronized: firmware={actual[1]}, desktop={actual[0]}")
            else:
                log(f"desktop synchronization not confirmed: state={actual}; not forcing firmware")
        except (GLib.Error, OSError) as error:
            log(f"cannot synchronize desktop with firmware: {error}; not retrying this unchanged state")

    def _tick(self):
        try:
            state = self._read_state()
        except (GLib.Error, OSError) as error:
            detail = str(error)
            if detail != self.read_error:
                log(f"cannot inspect power state: {detail}")
            self.read_error = detail
            self.observed_state = None
            return True
        self.read_error = None
        if state is None:
            self.observed_state = None
            return True

        now = time.monotonic()
        if state != self.observed_state:
            self.observed_state = state
            self.stable_since = now
            self.attempted_state = None
            log(f"observed: firmware={state[1]}, desktop={state[0]}")

        profile, firmware = state
        target = FIRMWARE_PROFILES.get(firmware)
        if target is None or profile not in FIRMWARE_PROFILES.values():
            # Unknown/custom modes must not be coerced into an arbitrary mode.
            return True
        if profile == target:
            return True
        # Give native kernel -> PPD notifications and desktop -> firmware
        # requests time to finish. One fallback per stable mismatch, no loop.
        if now - self.stable_since >= SETTLE_SECONDS and self.attempted_state != state:
            self.attempted_state = state
            self._sync_display(state)
        return True

    def run(self):
        log("firmware-first synchronization started; saved preferences and AC policies are not applied")
        self.loop.run()


if __name__ == "__main__":
    try:
        ProfileSync().run()
    except Exception as error:
        log(f"fatal error: {error}")
        sys.exit(1)
