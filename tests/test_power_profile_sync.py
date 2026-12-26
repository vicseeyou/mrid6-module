"""Firmware-first synchronization checks; never write the host's power settings."""

import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "profile_sync", Path(__file__).resolve().parents[1] / "power-profile-sync.py"
)
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


class ProfileSyncTest(unittest.TestCase):
    def setUp(self):
        self.clock = 10.0
        self.desktop = "performance"
        self.firmware = "balanced"
        self.writes = []
        self.write_error = False
        self.ignore_write = False
        self.read_error = False
        self.on_get = None
        bus = type("Bus", (), {
            "call_sync": lambda _bus, *args: self.call(*args),
            "signal_subscribe": lambda _bus, *args: 1,
        })()
        for p in (
            patch.object(sync.Gio, "bus_get_sync", return_value=bus),
            patch.object(sync.GLib, "timeout_add", return_value=1),
            patch.object(sync.time, "monotonic", lambda: self.clock),
            patch.object(sync, "log"),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.service = sync.ProfileSync()
        self.service._get_platform_profile = lambda: self.firmware

    def call(self, _name, _path, _iface, method, args, *_rest):
        if self.read_error:
            raise sync.GLib.Error("service unavailable")
        if method == "Get":
            if self.on_get:
                self.on_get()
            return sync.GLib.Variant("(v)", (sync.GLib.Variant("s", self.desktop),))
        self.assertEqual(method, "Set")
        target = args.unpack()[2]
        # Even when the public setter writes hardware, it may only request
        # the mode currently read from firmware, never a cached/intermediate one.
        self.assertEqual(target, sync.FIRMWARE_PROFILES[self.firmware])
        self.writes.append(target)
        if self.write_error:
            raise sync.GLib.Error("not authorized")
        if not self.ignore_write:
            self.desktop = target

    def tick(self, now):
        self.clock = now
        self.assertTrue(self.service._tick())

    def settle(self, now=10):
        self.tick(now)
        self.tick(now + sync.SETTLE_SECONDS)

    def test_startup_follows_firmware_not_cached_performance(self):
        self.settle()
        self.assertEqual(self.writes, ["balanced"])
        self.assertEqual(self.firmware, "balanced")
        self.assertEqual(self.desktop, "balanced")

    def test_aligned_profiles_never_write(self):
        self.firmware = "performance"
        for now in (10, 20, 100):
            self.tick(now)
        self.assertEqual(self.writes, [])

    def test_firmware_hotkey_change_updates_desktop(self):
        self.firmware = "performance"
        self.tick(10)
        self.firmware = "low-power"
        self.settle(11)
        self.assertEqual(self.writes, ["power-saver"])
        self.assertEqual(self.firmware, "low-power")

    def test_native_notification_does_not_cause_duplicate_set(self):
        self.tick(10)
        self.desktop = "balanced"
        self.settle(11)
        self.assertEqual(self.writes, [])

    def test_successful_desktop_request_is_not_undone(self):
        self.desktop = "balanced"
        self.tick(10)
        self.desktop = "performance"
        self.firmware = "performance"
        self.settle(11)
        self.assertEqual(self.writes, [])

    def test_desktop_request_has_time_to_reach_firmware(self):
        self.desktop = "balanced"
        self.tick(10)
        self.desktop = "performance"
        self.tick(11)
        self.tick(12)
        self.assertEqual(self.writes, [])
        self.firmware = "performance"
        self.settle(12.5)
        self.assertEqual(self.writes, [])

    def test_unconfirmed_request_displays_actual_firmware(self):
        self.desktop = "balanced"
        self.tick(10)
        self.desktop = "performance"
        self.settle(11)
        self.assertEqual(self.writes, ["balanced"])
        self.assertEqual(self.firmware, "balanced")

    def test_failed_sync_is_not_retried_forever(self):
        self.write_error = True
        self.settle()
        for now in (15, 30, 100, 1000):
            self.tick(now)
        self.assertEqual(self.writes, ["balanced"])

    def test_unconfirmed_sync_is_not_retried_forever(self):
        self.ignore_write = True
        self.settle()
        self.tick(100)
        self.assertEqual(self.writes, ["balanced"])

    def test_firmware_change_replaces_pending_target(self):
        self.tick(10)
        self.firmware = "low-power"
        self.tick(11)
        self.tick(12)
        self.assertEqual(self.writes, [])
        self.tick(13)
        self.assertEqual(self.writes, ["power-saver"])

    def test_final_read_discards_superseded_state(self):
        self.tick(10)
        reads = []
        def change_on_final_read():
            reads.append(True)
            if len(reads) == 2:
                self.firmware = "performance"
        self.on_get = change_on_final_read
        self.tick(12)
        self.assertEqual(self.writes, [])

    def test_torn_sample_during_desktop_request_is_discarded(self):
        self.on_get = lambda: setattr(self, "firmware", "performance")
        self.tick(10)
        self.assertIsNone(self.service.observed_state)
        self.assertEqual(self.writes, [])

    def test_unknown_firmware_mode_is_not_coerced(self):
        self.firmware = "custom"
        self.settle()
        self.assertEqual(self.writes, [])

    def test_service_unavailability_does_not_write(self):
        self.read_error = True
        self.settle()
        self.assertEqual(self.writes, [])
        self.read_error = False
        self.settle(20)
        self.assertEqual(self.writes, ["balanced"])

    def test_daemon_restart_rearms_only_firmware_following(self):
        self.write_error = True
        self.settle()
        self.write_error = False
        self.service._daemon_changed(None, None, None, None, None, None, None)
        self.settle(20)
        self.assertEqual(self.writes, ["balanced", "balanced"])


if __name__ == "__main__":
    unittest.main()
