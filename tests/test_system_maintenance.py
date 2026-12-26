"""No-root tests for the settings/repair catalog and command construction."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import system_maintenance as sm


class ToolkitTrustTest(unittest.TestCase):
    def test_rejects_missing_or_writable_root_tools(self):
        with patch.object(sm, "_is_root_dir", return_value=True), \
             patch.object(sm, "_is_root_executable", return_value=True), \
             patch.object(Path, "lstat", side_effect=FileNotFoundError):
            self.assertFalse(sm.root_toolkit_ready())
        with patch.object(sm, "_is_root_dir", return_value=False), \
             patch.object(sm, "_is_root_executable", return_value=True):
            self.assertFalse(sm.root_toolkit_ready())

    def test_requires_all_bundled_tools(self):
        real_lstat = Path.lstat
        root_names = {sm.ROOT_ADMIN, sm.ROOT_TOOLS, sm.ROOT_TOOLS / "network"}

        class FakeInfo:
            st_mode = 0
            st_uid = 0

        def fake_lstat(path):
            if path in root_names:
                raise FileNotFoundError
            return real_lstat(path)

        with patch.object(Path, "lstat", fake_lstat):
            self.assertFalse(sm.root_toolkit_ready())


class SelectionTest(unittest.TestCase):
    def test_unknown_item_and_missing_upstream_are_rejected(self):
        with self.assertRaises(ValueError):
            sm.validate_selection(["rm-rf"], None)
        with self.assertRaises(ValueError):
            sm.validate_selection(["wifi-hotspot"], None)
        with self.assertRaises(ValueError):
            sm.validate_selection(["wifi-hotspot"], "../wlan0")

    def test_admin_items_require_installed_root_tools(self):
        with patch.object(sm, "root_toolkit_ready", return_value=False):
            with self.assertRaises(RuntimeError):
                sm.validate_selection(["dns"])
            # A user-level item never needs the root toolkit or a password.
            self.assertEqual(sm.validate_selection(["power-profile"]), ["power-profile"])

    def test_root_command_is_allowlisted_and_has_no_user_paths(self):
        with patch.object(sm, "root_toolkit_ready", return_value=True):
            command = sm.build_root_command(
                ["power-profile", "helper", "dns", "wifi-hotspot"], "wlan0"
            )
        self.assertEqual(command[0], "/usr/bin/pkexec")
        self.assertEqual(command[1:4], ["/usr/bin/python3", "-I", str(sm.ROOT_ADMIN)])
        self.assertEqual(command[4:], [
            "--actions", "helper,dns,wifi-hotspot", "--upstream", "wlan0",
        ])
        self.assertNotIn("power-profile", command)

    def test_duplicate_items_are_collapsed(self):
        with patch.object(sm, "root_toolkit_ready", return_value=True):
            chosen = sm.validate_selection(["dns", "dns"])
            command = sm.build_root_command(chosen)
        self.assertEqual(chosen, ["dns"])
        self.assertEqual(command[-1], "dns")

    def test_non_admin_only_returns_no_root_command(self):
        self.assertIsNone(sm.build_root_command(["power-profile"]))


class RunRepairsTest(unittest.TestCase):
    def test_user_installer_runs_without_pkexec(self):
        calls = []

        def fake_run(args, **kwargs):
            calls.append(args)
            return type("Result", (), {"returncode": 0, "stdout": "ok", "stderr": ""})()

        with patch.object(sm, "root_toolkit_ready", return_value=False), \
             patch.object(sm, "SYSTEM_POWER_SCRIPT", Path("/nonexistent/power-profile-sync.py")), \
             patch.object(sm, "SYSTEM_POWER_UNIT", Path("/nonexistent/mrid6-power-profile-sync.service")), \
             patch.object(sm, "POWER_INSTALLER", ROOT / "install-power-profile-sync.sh"), \
             patch.object(sm, "_run", side_effect=fake_run):
            ok, output = sm.run_repairs(["power-profile"])
        self.assertTrue(ok)
        self.assertIn("电源档同步服务", output)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "/usr/bin/bash")
        self.assertEqual(calls[0][1], str(ROOT / "install-power-profile-sync.sh"))

    def test_cancelled_authorization_is_reported(self):
        with patch.object(sm, "root_toolkit_ready", return_value=True), \
             patch.object(sm, "_run", return_value=type(
                 "Result", (), {"returncode": 126, "stdout": "", "stderr": "Request dismissed"}
             )()):
            ok, output = sm.run_repairs(["dns"])
        self.assertFalse(ok)
        self.assertIn("系统授权已取消", output)

    def test_progress_mentions_authorization_for_admin_items(self):
        messages = []
        with patch.object(sm, "root_toolkit_ready", return_value=True), \
             patch.object(sm, "_run", return_value=type(
                 "Result", (), {"returncode": 0, "stdout": "done", "stderr": ""}
             )()):
            ok, _output = sm.run_repairs(["upower"], progress=messages.append)
        self.assertTrue(ok)
        self.assertTrue(any("输入密码" in message for message in messages))


class ProbeTest(unittest.TestCase):
    def make_modules(self, kernels, status_text):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        root = Path(holder.name)
        for kernel in kernels:
            build = root / kernel / "build"
            build.mkdir(parents=True)
            (build / "Makefile").write_text("obj-m := x.o\n")
        status = type("Status", (), {"stdout": status_text})()
        return root, status

    def test_kernel_probe_reads_running_kernel_state_with_notes(self):
        root, status = self.make_modules(
            ["7.3.9-2-cachyos"],
            "mrid6-bitland/2026.12.20.abc, 7.3.9-2-cachyos, x86_64: installed (Original modules exist)\n",
        )
        with patch.object(sm, "MODULES_ROOT", root), \
             patch.object(sm, "running_kernel", return_value="7.3.9-2-cachyos"), \
             patch.object(sm.shutil, "which", return_value="/usr/bin/dkms"), \
             patch.object(sm, "_run", return_value=status):
            result = sm.probe_kernel()
        self.assertEqual(result["state"], "ok")
        self.assertIn("当前内核已安装", result["text"])
        self.assertIn("7.3.9-2-cachyos", result["detail"])
        self.assertNotIn("Original modules exist", result["detail"])
        self.assertIn("已替换系统原有同名模块", result["detail"])

    def test_kernel_probe_reports_pending_reboot_when_newer_driver_is_ready(self):
        root, status = self.make_modules(
            ["6.18.69-1-cachyos-lts", "7.4.0-5-cachyos"],
            "mrid6-bitland/2026.12.20.abc, 6.18.69-1-cachyos-lts, x86_64: installed\n"
            "mrid6-bitland/2026.12.20.abc, 7.4.0-5-cachyos, x86_64: installed (Original modules exist)\n",
        )
        with patch.object(sm, "MODULES_ROOT", root), \
             patch.object(sm, "running_kernel", return_value="7.4.0-4-cachyos"), \
             patch.object(sm.shutil, "which", return_value="/usr/bin/dkms"), \
             patch.object(sm, "_run", return_value=status):
            result = sm.probe_kernel()
        self.assertEqual(result["state"], "reboot")
        self.assertIn("需要重启进入新内核", result["text"])
        self.assertIn("7.4.0-4-cachyos", result["detail"])
        self.assertIn("7.4.0-5-cachyos", result["detail"])
        self.assertIn("均已就绪", result["detail"])
        self.assertNotIn("6.18.69-1-cachyos-lts", result["detail"])

    def test_kernel_probe_does_not_suggest_other_flavor_for_reboot(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        root = Path(holder.name)
        for kernel, pkgbase in [
            ("6.18.69-1-cachyos-lts", "linux-cachyos-lts"),
            ("7.4.0-5-cachyos", "linux-cachyos"),
        ]:
            build = root / kernel / "build"
            build.mkdir(parents=True)
            (build / "Makefile").write_text("all:\n")
            (root / kernel / "pkgbase").write_text(pkgbase + "\n")
        with patch.object(sm, "MODULES_ROOT", root), \
             patch.object(sm, "running_kernel", return_value="7.4.0-4-cachyos-lts"), \
             patch.object(sm.shutil, "which", return_value="/usr/bin/dkms"):
            result = sm.probe_kernel()
        self.assertEqual(result["state"], "action")
        self.assertIn("当前内核缺少 headers", result["text"])
        self.assertNotIn("需要重启进入新内核", result["text"])
        self.assertIn("linux-cachyos-lts-headers", result["detail"])

    def test_kernel_probe_pending_reboot_with_headers_but_no_dkms_yet(self):
        root, status = self.make_modules(
            ["7.4.0-5-cachyos"],
            "mrid6-bitland/2026.12.20.abc, 6.18.69-1-cachyos-lts, x86_64: installed\n",
        )
        with patch.object(sm, "MODULES_ROOT", root), \
             patch.object(sm, "running_kernel", return_value="7.4.0-4-cachyos"), \
             patch.object(sm.shutil, "which", return_value="/usr/bin/dkms"), \
             patch.object(sm, "_run", return_value=status):
            result = sm.probe_kernel()
        self.assertEqual(result["state"], "reboot")
        self.assertIn("headers 已安装", result["detail"])
        self.assertIn("重启后如果驱动尚未就绪", result["detail"])

    def test_kernel_probe_only_requires_running_kernel(self):
        root, status = self.make_modules(
            ["6.18.68-1-cachyos-lts", "7.3.9-2-cachyos"],
            "mrid6-bitland/2026.12.20.abc, 7.3.9-2-cachyos, x86_64: installed\n",
        )
        with patch.object(sm, "MODULES_ROOT", root), \
             patch.object(sm, "running_kernel", return_value="7.3.9-2-cachyos"), \
             patch.object(sm.shutil, "which", return_value="/usr/bin/dkms"), \
             patch.object(sm, "_run", return_value=status):
            result = sm.probe_kernel()
        self.assertEqual(result["state"], "ok")
        self.assertIn("当前内核已安装", result["text"])

    def test_kernel_probe_reports_running_kernel_needing_repair(self):
        root, status = self.make_modules(
            ["6.18.68-1-cachyos-lts", "7.3.9-2-cachyos"],
            "mrid6-bitland/2026.12.20.abc, 6.18.68-1-cachyos-lts, x86_64: installed\n",
        )
        with patch.object(sm, "MODULES_ROOT", root), \
             patch.object(sm, "running_kernel", return_value="7.3.9-2-cachyos"), \
             patch.object(sm.shutil, "which", return_value="/usr/bin/dkms"), \
             patch.object(sm, "_run", return_value=status):
            result = sm.probe_kernel()
        self.assertEqual(result["state"], "action")
        self.assertIn("当前内核需要修复", result["text"])
        self.assertIn("7.3.9-2-cachyos", result["detail"])
        self.assertIn("修复内核驱动", result["detail"])

    def test_kernel_probe_needs_running_kernel_headers(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        with patch.object(sm, "MODULES_ROOT", Path(holder.name)), \
             patch.object(sm, "running_kernel", return_value="9.9.9-cachyos"), \
             patch.object(sm.shutil, "which", return_value="/usr/bin/dkms"):
            result = sm.probe_kernel()
        self.assertEqual(result["state"], "action")
        self.assertIn("9.9.9-cachyos", result["detail"])
        self.assertIn("修复内核驱动", result["detail"])

    def test_kernel_probe_offers_dkms_install_when_missing(self):
        root, _status = self.make_modules(["7.3.9-2-cachyos"], "")
        with patch.object(sm, "MODULES_ROOT", root), \
             patch.object(sm, "running_kernel", return_value="7.3.9-2-cachyos"), \
             patch.object(sm.shutil, "which", return_value=None):
            result = sm.probe_kernel()
        self.assertEqual(result["state"], "action")
        self.assertIn("需要安装 DKMS", result["text"])

    def test_headers_package_fallback_names(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        root = Path(holder.name)
        self.assertEqual(sm.kernel_headers_package("7.3.9-2-cachyos", root),
                         "linux-cachyos-headers")
        self.assertEqual(sm.kernel_headers_package("6.18.68-1-cachyos-lts", root),
                         "linux-cachyos-lts-headers")
        (root / "7.3.9-2-cachyos").mkdir()
        (root / "7.3.9-2-cachyos" / "pkgbase").write_text("linux-custom\n")
        self.assertEqual(sm.kernel_headers_package("7.3.9-2-cachyos", root),
                         "linux-custom-headers")

    def test_tailscale_is_not_a_maintenance_item(self):
        self.assertNotIn("tailscale-manual", sm.ITEM_BY_ID)
        with self.assertRaises(ValueError):
            sm.validate_selection(["tailscale-manual"])


class OtherProbeTest(unittest.TestCase):
    def test_hotspot_probe_flags_missing_tools_before_configuration(self):
        with patch.object(sm.shutil, "which", return_value=None):
            result = sm.probe_hotspot()
        self.assertEqual(result["state"], "unavailable")
        self.assertIn("iw", result["detail"])
        self.assertIn("ufw", result["detail"])

    def test_hotspot_repair_copy_says_kde_fix_is_bundled(self):
        self.assertIn("内建 KDE 通用“热点”按钮修复", sm.ITEM_BY_ID["wifi-hotspot"]["description"])
        result = sm.hotspot_profile_issue(
            "other-uuid", "other-uuid:wlan0:infrastructure:yes\n"
        )
        self.assertEqual(result["state"], "action")
        self.assertIn("先把上游切回 wlan0", result["detail"])
        self.assertIn("修复已随本软件包安装", result["detail"])

    def test_hotspot_probe_detects_ap0_station_autoconnect(self):
        result = sm.hotspot_profile_issue(
            "",
            "bad-uuid:ap0:infrastructure:yes\n"
            f"{sm.WIFI_PROFILE_UUID}:ap0:ap:no\n"
            "upstream-uuid:wlan0:infrastructure:yes\n",
        )
        self.assertEqual(result["state"], "action")
        self.assertIn("ap0 有普通 Wi‑Fi 自动连接配置", result["text"])
        self.assertIn("不影响 wlan0 上网", result["detail"])

    def test_hotspot_probe_detects_unexpected_active_ap0_profile(self):
        result = sm.hotspot_profile_issue("temporary-hotspot", "")
        self.assertEqual(result["state"], "action")
        self.assertIn("ap0 正被其他连接占用", result["text"])

    def test_hotspot_probe_recognizes_kde_ap_profile_on_ap0(self):
        result = sm.hotspot_profile_issue(
            "temporary-hotspot", "temporary-hotspot:ap0:ap:no\n"
        )
        self.assertEqual(result["state"], "ok")
        self.assertIn("其他热点正在 ap0 运行", result["text"])

    def test_hotspot_probe_accepts_expected_ap_and_disabled_station_profile(self):
        result = sm.hotspot_profile_issue(
            sm.WIFI_PROFILE_UUID,
            "bad-uuid:ap0:infrastructure:no\n"
            f"{sm.WIFI_PROFILE_UUID}:ap0:ap:no\n"
            "upstream-uuid:wlan0:infrastructure:yes\n",
        )
        self.assertIsNone(result)

    def test_power_probe_flags_stopped_power_profiles(self):
        status = type("Status", (), {"stdout": "inactive\n"})()
        with patch.object(sm, "_run", return_value=status):
            result = sm.probe_power()
        self.assertEqual(result["state"], "unavailable")
        self.assertIn("Power Profiles", result["text"])

    def test_power_probe_enables_system_unit_when_present(self):
        calls = []
        script_ok = type("Path", (), {"is_file": lambda self: True})()
        unit_ok = type("Path", (), {"is_file": lambda self: True})()

        def fake_run(args, **kwargs):
            calls.append(args)
            if args[:3] == ["/usr/bin/systemctl", "is-active", sm.POWER_PROFILES_SERVICE]:
                out = "active\n"
            elif "is-active" in args:
                out = "active\n"
            elif "is-enabled" in args:
                out = "enabled\n"
            else:
                out = ""
            return type("Result", (), {"returncode": 0, "stdout": out, "stderr": ""})()

        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        with patch.object(sm, "root_toolkit_ready", return_value=True), \
             patch.object(sm, "SYSTEM_POWER_SCRIPT", script_ok), \
             patch.object(sm, "SYSTEM_POWER_UNIT", unit_ok), \
             patch.object(sm, "USER_UNIT_DIR", Path(holder.name) / "systemd" / "user"), \
             patch.object(sm, "_run", side_effect=fake_run):
            ok, output = sm.run_repairs(["power-profile"])
        self.assertTrue(ok)
        self.assertIn("电源档同步服务", output)
        self.assertTrue(any(call[:4] == ["/usr/bin/systemctl", "--user", "enable",
                                         "mrid6-power-profile-sync.service"]
                            for call in calls))
        self.assertTrue(any(call[:4] == ["/usr/bin/systemctl", "--user", "restart",
                                         "mrid6-power-profile-sync.service"]
                            for call in calls))
        self.assertFalse(any(call[0] == "/usr/bin/bash" for call in calls))

    def test_power_probe_falls_back_to_bundled_installer(self):
        calls = []

        def fake_run(args, **kwargs):
            calls.append(args)
            return type("Result", (), {"returncode": 0, "stdout": "ok", "stderr": ""})()

        with patch.object(sm, "root_toolkit_ready", return_value=False), \
             patch.object(sm, "POWER_INSTALLER", ROOT / "install-power-profile-sync.sh"), \
             patch.object(sm, "SYSTEM_POWER_SCRIPT", Path("/nonexistent/power-profile-sync.py")), \
             patch.object(sm, "SYSTEM_POWER_UNIT", Path("/nonexistent/unit")), \
             patch.object(sm, "_run", side_effect=fake_run):
            ok, output = sm.run_repairs(["power-profile"])
        self.assertTrue(ok)
        self.assertEqual(calls[0][0], "/usr/bin/bash")


class DispatcherAllowlistTest(unittest.TestCase):
    def test_dispatcher_has_no_tailscale_and_only_fixed_actions(self):
        spec = importlib.util.spec_from_file_location(
            "dispatcher_test", ROOT / "system_maintenance_dispatcher.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.ALLOWED,
                         {"helper", "kernel-dkms", "upower", "dns", "wifi-hotspot",
                          "app-update"})
        self.assertNotIn("power-profile", module.ALLOWED)

    def test_update_command_is_fixed_and_has_no_user_paths(self):
        with patch.object(sm, "root_toolkit_ready", return_value=True):
            command = sm.build_update_command()
        self.assertEqual(command, [
            "/usr/bin/pkexec", "/usr/bin/python3", "-I", str(sm.ROOT_ADMIN),
            "--actions", "app-update",
        ])
        with patch.object(sm, "root_toolkit_ready", return_value=False):
            with self.assertRaises(RuntimeError):
                sm.build_update_command()

    def test_run_app_update_reports_download_and_authorization_progress(self):
        messages = []
        result = type("Result", (), {
            "returncode": 0, "stdout": "已安装应用更新", "stderr": "",
        })()
        with patch.object(sm, "build_update_command", return_value=["fixed"]), \
             patch.object(sm, "_run", return_value=result) as run:
            ok, output = sm.run_app_update(progress=messages.append)
        self.assertTrue(ok)
        self.assertIn("已安装应用更新", output)
        self.assertTrue(any("下载并校验更新" in message for message in messages))
        self.assertTrue(any("输入密码" in message for message in messages))
        run.assert_called_once()

    def test_run_app_update_reports_cancelled_authorization(self):
        with patch.object(sm, "build_update_command", return_value=["fixed"]), \
             patch.object(sm, "_run", return_value=type(
                 "Result", (), {"returncode": 126, "stdout": "", "stderr": "Request dismissed"}
             )()):
            ok, output = sm.run_app_update()
        self.assertFalse(ok)
        self.assertIn("系统授权已取消", output)


class KernelInstallTest(unittest.TestCase):
    def load_installer(self):
        spec = importlib.util.spec_from_file_location(
            "install_kernel_test", ROOT / "install-kernel-dkms.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def make_tree(self, kernels):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        base = Path(holder.name)
        for root_name in ("lib", "usr_lib", "src", "backups"):
            (base / root_name).mkdir()
        modules = base / "lib" / "modules"
        for kernel in kernels:
            build = modules / kernel / "build"
            build.mkdir(parents=True)
            (build / "Makefile").write_text("all:\n")
        (base / "usr_lib" / "modules").mkdir()
        return base, modules

    def fake_runner(self, calls, *, build_ok=True, install_ok=True):
        def run(args, **kwargs):
            args = list(args)
            calls.append(args)
            text = ""
            if args[:2] == ["/usr/bin/dkms", "status"]:
                text = ""
            elif args[:2] == ["/usr/bin/dkms", "build"] and not build_ok:
                return type("Result", (), {"returncode": 1, "stdout": "", "stderr": "build failed"})()
            elif args[:2] == ["/usr/bin/dkms", "install"] and not install_ok:
                return type("Result", (), {"returncode": 1, "stdout": "", "stderr": "install failed"})()
            elif args[:2] == ["/usr/bin/modinfo", "-k"]:
                text = "/usr/lib/modules/x/updates/dkms/bitland-mifs-wmi.ko\n"
            return type("Result", (), {"returncode": 0, "stdout": text, "stderr": ""})()
        return run

    def test_builds_only_running_kernel_and_never_unloads(self):
        module = self.load_installer()
        base, modules = self.make_tree([
            "6.18.68-1-cachyos-lts", "7.3.9-2-cachyos",
        ])
        calls = []
        code, output = module.install_kernel(
            "7.3.9-2-cachyos",
            modules_root=modules,
            installed_modules_root=base / "usr_lib" / "modules",
            usr_src_root=base / "src",
            backup_root=base / "backups",
            source_dir=ROOT,
            run=self.fake_runner(calls),
            which=lambda *_a, **_k: "/usr/bin/dkms",
        )
        self.assertEqual(code, 0)
        self.assertIn("7.3.9-2-cachyos", output)
        self.assertIn("未卸载或重载当前驱动", output)
        builds = [c for c in calls if c[:2] == ["/usr/bin/dkms", "build"]]
        self.assertEqual(len(builds), 1)
        self.assertEqual(builds[0][-2:], ["-k", "7.3.9-2-cachyos"])
        installs = [c for c in calls if c[:2] == ["/usr/bin/dkms", "install"]]
        self.assertEqual(len(installs), 1)
        self.assertEqual(installs[0][-2:], ["-k", "7.3.9-2-cachyos"])
        self.assertFalse(any("modprobe" in part or "reboot" in part
                             for c in calls for part in c))
        # One source tree under the injected /usr/src: DKMS path setup happened.
        destinations = list((base / "src").glob("mrid6-bitland-*"))
        self.assertEqual(len(destinations), 1)
        self.assertEqual((destinations[0] / "dkms.conf").read_text().count("@VERSION@"), 0)

    def test_missing_headers_attempts_package_install_then_fails_clearly(self):
        module = self.load_installer()
        base, modules = self.make_tree([])
        (modules / "9.9.9-cachyos").mkdir(parents=True)
        (modules / "9.9.9-cachyos" / "pkgbase").write_text("linux-cachyos\n")
        calls = []

        def run(args, **kwargs):
            args = list(args)
            calls.append(args)
            if args[:2] == ["/usr/bin/pacman", "-S"]:
                return type("Result", (), {"returncode": 1, "stdout": "", "stderr": "download failed"})()
            if args[:2] == ["/usr/bin/pacman", "-Q"]:
                return type("Result", (), {"returncode": 1, "stdout": "", "stderr": ""})()
            return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        with self.assertRaises(RuntimeError) as context:
            module.install_kernel(
                "9.9.9-cachyos",
                modules_root=modules,
                installed_modules_root=base / "usr_lib" / "modules",
                usr_src_root=base / "src",
                backup_root=base / "backups",
                source_dir=ROOT,
                run=run,
                which=lambda *_a, **_k: "/usr/bin/dkms",
            )
        message = str(context.exception)
        self.assertIn("linux-cachyos-headers", message)
        self.assertIn("未找到当前运行内核 9.9.9-cachyos 的 headers", message)
        self.assertTrue(any(c[:4] == ["/usr/bin/pacman", "-S", "--needed", "--noconfirm"]
                            for c in calls))
        self.assertFalse(any(c[:2] == ["/usr/bin/dkms", "build"] for c in calls))

    def test_pending_reboot_refuses_to_reinstall_headers_for_old_kernel(self):
        module = self.load_installer()
        base, modules = self.make_tree(["7.4.0-5-cachyos"])
        (modules / "7.4.0-5-cachyos" / "pkgbase").write_text("linux-cachyos\n")
        (modules / "7.4.0-4-cachyos").mkdir()
        calls = []
        with self.assertRaises(RuntimeError) as context:
            module.install_kernel(
                "7.4.0-4-cachyos",
                modules_root=modules,
                installed_modules_root=base / "usr_lib" / "modules",
                usr_src_root=base / "src",
                backup_root=base / "backups",
                source_dir=ROOT,
                run=self.fake_runner(calls),
                which=lambda *_a, **_k: "/usr/bin/dkms",
            )
        message = str(context.exception)
        self.assertIn("7.4.0-5-cachyos", message)
        self.assertIn("请保存工作并重启进入 7.4.0-5-cachyos", message)
        self.assertFalse(any(c[0] == "/usr/bin/pacman" for c in calls))
        self.assertFalse(any(c[:2] == ["/usr/bin/dkms", "build"] for c in calls))

    def test_already_installed_headers_for_old_kernel_do_not_rerun_pacman(self):
        module = self.load_installer()
        base, modules = self.make_tree([])
        (modules / "9.9.9-cachyos").mkdir(parents=True)
        (modules / "9.9.9-cachyos" / "pkgbase").write_text("linux-cachyos\n")
        calls = []

        def run(args, **kwargs):
            args = list(args)
            calls.append(args)
            if args[:2] == ["/usr/bin/pacman", "-Q"]:
                return type("Result", (), {
                    "returncode": 0, "stdout": "linux-cachyos-headers 9.9.9-2\n", "stderr": "",
                })()
            return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        with self.assertRaises(RuntimeError) as context:
            module.install_kernel(
                "9.9.9-cachyos",
                modules_root=modules,
                installed_modules_root=base / "usr_lib" / "modules",
                usr_src_root=base / "src",
                backup_root=base / "backups",
                source_dir=ROOT,
                run=run,
                which=lambda *_a, **_k: "/usr/bin/dkms",
            )
        message = str(context.exception)
        self.assertIn("linux-cachyos-headers 9.9.9-2", message)
        self.assertIn("不匹配", message)
        self.assertFalse(any(c[:2] == ["/usr/bin/pacman", "-S"] for c in calls))
        self.assertFalse(any(c[:2] == ["/usr/bin/dkms", "build"] for c in calls))

    def test_installed_headers_still_installs_missing_dkms_then_builds(self):
        module = self.load_installer()
        base, modules = self.make_tree(["7.3.9-2-cachyos"])
        calls = []

        def run(args, **kwargs):
            args = list(args)
            calls.append(args)
            text = ""
            if args[:2] == ["/usr/bin/modinfo", "-k"]:
                text = "/usr/lib/modules/x/updates/dkms/bitland-mifs-wmi.ko\n"
            return type("Result", (), {"returncode": 0, "stdout": text, "stderr": ""})()

        state = {"installed": False}

        def which(name, **_kwargs):
            return "/usr/bin/dkms" if state["installed"] else None

        def run_and_mark(args, **kwargs):
            result = run(args, **kwargs)
            if args[:2] == ["/usr/bin/pacman", "-S"]:
                state["installed"] = True
            return result

        code, output = module.install_kernel(
            "7.3.9-2-cachyos",
            modules_root=modules,
            installed_modules_root=base / "usr_lib" / "modules",
            usr_src_root=base / "src",
            backup_root=base / "backups",
            source_dir=ROOT,
            run=run_and_mark,
            which=which,
        )
        self.assertEqual(code, 0)
        self.assertIn("未安装 DKMS，正在从软件源安装", output)
        self.assertEqual(calls[0], ["/usr/bin/pacman", "-S", "--needed", "--noconfirm", "dkms"])
        self.assertTrue(any(c[:2] == ["/usr/bin/dkms", "build"] for c in calls))

    def test_build_failure_stops_before_install(self):
        module = self.load_installer()
        base, modules = self.make_tree(["7.3.9-2-cachyos"])
        calls = []
        with self.assertRaises(RuntimeError) as context:
            module.install_kernel(
                "7.3.9-2-cachyos",
                modules_root=modules,
                installed_modules_root=base / "usr_lib" / "modules",
                usr_src_root=base / "src",
                backup_root=base / "backups",
                source_dir=ROOT,
                run=self.fake_runner(calls, build_ok=False),
                which=lambda *_a, **_k: "/usr/bin/dkms",
            )
        self.assertIn("build failed", str(context.exception))
        self.assertFalse(any(c[:2] == ["/usr/bin/dkms", "install"] for c in calls))
        self.assertFalse(any(c[:2] == ["/usr/bin/depmod", "-a"] for c in calls))


if __name__ == "__main__":
    unittest.main()
