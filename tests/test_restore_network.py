"""No-root tests for the hotspot restore profile safeguards."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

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


class UpstreamMigrationTest(unittest.TestCase):
    def _profiles(self):
        return {
            "ap-station": {
                "interface": "ap0", "mode": "infrastructure",
                "autoconnect": "yes", "ssid": "荣耀Magic6 Pro",
            },
            "wlan-station": {
                "interface": "wlan0", "mode": "infrastructure",
                "autoconnect": "yes", "ssid": "荣耀Magic6 Pro",
            },
            "wlan-other": {
                "interface": "wlan0", "mode": "infrastructure",
                "autoconnect": "yes", "ssid": "Another",
            },
            "hotspot": {
                "interface": "ap0", "mode": "ap",
                "autoconnect": "no", "ssid": "CachyOS-Hotspot",
            },
        }

    def test_detects_matching_wlan0_profile_when_ap0_is_occupied(self):
        candidate = restore_network.resolve_migration_candidate(
            self._profiles(), "ap-station", "wlan0", None,
        )
        self.assertEqual(candidate, "wlan-station")

    def test_no_migration_when_upstream_already_connected(self):
        self.assertIsNone(restore_network.resolve_migration_candidate(
            self._profiles(), "ap-station", "wlan0", (36, 5180),
        ))

    def test_refuses_when_no_matching_wlan_profile_exists(self):
        profiles = self._profiles()
        del profiles["wlan-station"]
        with self.assertRaisesRegex(RuntimeError, "没有找到与它同名"):
            restore_network.resolve_migration_candidate(
                profiles, "ap-station", "wlan0", None,
            )

    def test_requires_connected_upstream_when_ap0_is_idle(self):
        with self.assertRaisesRegex(RuntimeError, "请先连接上游"):
            restore_network.resolve_migration_candidate(
                self._profiles(), "", "wlan0", None,
            )

    def test_migrate_brings_up_wlan_before_retiring_ap0(self):
        calls = []
        state = {"wlan0_channel": None}

        def runner(*args, **kwargs):
            calls.append(args)
            if "GENERAL.CON-UUID" in args:
                return type("Result", (), {"stdout": "ap-station\n", "returncode": 0})()
            if "connection" in args and "up" in args:
                state["wlan0_channel"] = (36, 5180)
            return type("Result", (), {"stdout": "", "returncode": 0, "stderr": ""})()

        with patch.object(restore_network, "wifi_profiles", return_value=self._profiles()), \
             patch.object(restore_network, "upstream_channel",
                          side_effect=lambda _iface, _runner=None: state["wlan0_channel"]):
            migration = restore_network.migrate_occupied_ap0(
                "wlan0", runner=runner, wait=lambda _s: None,
            )

        self.assertEqual(migration["active_uuid"], "ap-station")
        self.assertEqual(migration["candidate"], "wlan-station")
        up_index = next(i for i, call in enumerate(calls)
                        if "connection" in call and "up" in call)
        down_index = next(i for i, call in enumerate(calls)
                          if "connection" in call and "down" in call)
        self.assertLess(up_index, down_index)
        down_call = calls[down_index]
        self.assertIn("ap-station", down_call)

    def test_migrate_leaves_ap0_alone_when_wlan0_activation_fails(self):
        calls = []

        def runner(*args, **kwargs):
            calls.append(args)
            if "GENERAL.CON-UUID" in args:
                return type("Result", (), {"stdout": "ap-station\n", "returncode": 0})()
            if "connection" in args and "up" in args:
                return type("Result", (), {
                    "stdout": "", "stderr": "无法连接", "returncode": 4,
                })()
            return type("Result", (), {"stdout": "", "returncode": 0, "stderr": ""})()

        with patch.object(restore_network, "wifi_profiles", return_value=self._profiles()):
            with self.assertRaisesRegex(RuntimeError, "无法连接同一上游"):
                restore_network.migrate_occupied_ap0(
                    "wlan0", runner=runner, wait=lambda _s: None,
                )
        self.assertFalse(any("modify" in call or "down" in call for call in calls))

    def test_migration_when_upstream_connected_retires_ap0_without_switching(self):
        calls = []

        def runner(*args, **kwargs):
            calls.append(args)
            if "GENERAL.CON-UUID" in args:
                return type("Result", (), {"stdout": "ap-station\n", "returncode": 0})()
            return type("Result", (), {"stdout": "", "returncode": 0, "stderr": ""})()

        with patch.object(restore_network, "wifi_profiles", return_value=self._profiles()), \
             patch.object(restore_network, "upstream_channel", return_value=(36, 5180)):
            migration = restore_network.migrate_occupied_ap0(
                "wlan0", runner=runner, wait=lambda _s: None,
            )

        self.assertEqual(migration["candidate"], None)
        self.assertFalse(any(
            "up" in call and "wlan-station" in call for call in calls
        ))
        self.assertTrue(any("down" in call and "ap-station" in call for call in calls))

    def test_migrate_failure_to_retire_ap0_restores_original_autoconnect(self):
        calls = []

        def runner(*args, **kwargs):
            calls.append(args)
            if "GENERAL.CON-UUID" in args:
                return type("Result", (), {"stdout": "ap-station\n", "returncode": 0})()
            if "down" in args and "ap-station" in args:
                return type("Result", (), {
                    "stdout": "", "returncode": 4, "stderr": "失败",
                })()
            return type("Result", (), {"stdout": "", "returncode": 0, "stderr": ""})()

        with patch.object(restore_network, "wifi_profiles", return_value=self._profiles()), \
             patch.object(restore_network, "upstream_channel",
                          side_effect=[None, (36, 5180)]):
            with self.assertRaisesRegex(RuntimeError, "无法断开 ap0"):
                restore_network.migrate_occupied_ap0(
                    "wlan0", runner=runner, wait=lambda _s: None,
                )

        restore_calls = [call for call in calls if "modify" in call and "ap-station" in call]
        self.assertTrue(any("yes" in call for call in restore_calls))
        self.assertTrue(any(
            "down" in call and "wlan-station" in call for call in calls
        ))

    def test_rollback_restores_wlan_and_ap0_autoconnect(self):
        calls = []

        def runner(*args, **kwargs):
            calls.append(args)
            if "GENERAL.CON-UUID" in args:
                return type("Result", (), {"stdout": "ap-station\n", "returncode": 0})()
            return type("Result", (), {"stdout": "", "returncode": 0, "stderr": ""})()

        restore_network.rollback_migration({
            "active_uuid": "ap-station",
            "candidate": "wlan-station",
            "previous_candidate_auto": "yes",
        }, runner)
        self.assertTrue(any("down" in call and "wlan-station" in call for call in calls))
        self.assertTrue(any(
            "modify" in call and "ap-station" in call and "yes" in call
            for call in calls
        ))
        self.assertFalse(any("up" in call and "ap-station" in call for call in calls))

    def test_rollback_reactivates_ap0_when_it_was_left_down(self):
        calls = []

        def runner(*args, **kwargs):
            calls.append(args)
            if "GENERAL.CON-UUID" in args:
                return type("Result", (), {"stdout": "", "returncode": 0})()
            return type("Result", (), {"stdout": "", "returncode": 0, "stderr": ""})()

        restore_network.rollback_migration({
            "active_uuid": "ap-station",
            "candidate": None,
            "previous_candidate_auto": None,
        }, runner)
        self.assertTrue(any("up" in call and "ap-station" in call for call in calls))


if __name__ == "__main__":
    unittest.main()
