"""No-root tests for the hotspot restore profile safeguards."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("restore_network_test", ROOT / "restore-network.py")
restore_network = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(restore_network)


class DisableApStationAutoconnectTest(unittest.TestCase):
    def test_disables_only_auto_connecting_non_ap_profiles_bound_to_ap0(self):
        changed = []
        calls = []

        def runner(*args, quiet=False, **kwargs):
            calls.append(args)
            if args[:4] == ("/usr/bin/nmcli", "-g", "UUID", "connection"):
                return type("Result", (), {
                    "stdout": "upstream\nap-station\nap-no-auto\nap-profile\n",
                    "returncode": 0,
                })()
            if "show" in args and "uuid" in args:
                uuid = args[-1]
                settings = {
                    "upstream": "wlan0\ninfrastructure\nyes\n",
                    "ap-station": "ap0\ninfrastructure\nyes\n",
                    "ap-no-auto": "ap0\ninfrastructure\nno\n",
                    "ap-profile": "ap0\nap\nno\n",
                }
                return type("Result", (), {"stdout": settings[uuid], "returncode": 0})()
            changed.append(args)
            return type("Result", (), {"stdout": "", "returncode": 0})()

        result = restore_network.disable_ap_station_autoconnect(runner)

        self.assertEqual(result, [("ap-station", "yes")])
        self.assertEqual(len(changed), 1)
        self.assertEqual(changed[0][-2:], ("connection.autoconnect", "no"))
        self.assertIn("ap-station", changed[0])
        self.assertNotIn("upstream", str(changed))

    def test_does_not_modify_profiles_if_listing_fails(self):
        calls = []

        def runner(*args, quiet=False, **kwargs):
            calls.append(args)
            return type("Result", (), {"stdout": "", "returncode": 1})()

        self.assertEqual(restore_network.disable_ap_station_autoconnect(runner), [])
        self.assertEqual(len(calls), 1)

    def test_rolls_back_changes_if_a_later_profile_update_fails(self):
        calls = []

        def runner(*args, quiet=False, **kwargs):
            calls.append(args)
            if args[:4] == ("/usr/bin/nmcli", "-g", "UUID", "connection"):
                return type("Result", (), {"stdout": "first\nsecond\n", "returncode": 0})()
            if "show" in args and "uuid" in args:
                return type("Result", (), {
                    "stdout": "ap0\ninfrastructure\nyes\n", "returncode": 0,
                })()
            if "modify" in args and "second" in args:
                raise RuntimeError("simulated failure")
            return type("Result", (), {"stdout": "", "returncode": 0})()

        with self.assertRaisesRegex(RuntimeError, "simulated failure"):
            restore_network.disable_ap_station_autoconnect(runner)

        rollback = [call for call in calls if "modify" in call and "first" in call]
        self.assertEqual(len(rollback), 2)
        self.assertIn("no", rollback[0])
        self.assertIn("yes", rollback[1])


if __name__ == "__main__":
    unittest.main()
