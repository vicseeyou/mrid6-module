#!/usr/bin/python3
"""驯龙高手: MRID6 GPU mode and keyboard light control center."""

from __future__ import annotations

import glob
import os
import subprocess
import sys
import threading
import time

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from app_icon import APP_ICON_NAME
from keyboard_light_panel import KeyboardLightPanel
from maintenance_panel import MaintenancePanel
from privileged_session import HelperSession
from ui_theme import app_icon_picture, install_style

GUID = "B60BFB48-3E5B-49E4-A0E9-8CFFE1B3434B"
SYSFS_GLOB = f"/sys/bus/wmi/devices/{GUID}*/gpu_mode"
HELPER = "/usr/lib/mrid6-module/mrid6-gpu-mode-helper.py"
MODES = {"hybrid": "混合模式", "discrete": "独显直连"}
MODE_DESCRIPTIONS = {
    "hybrid": "内屏由核显驱动，兼顾续航与日常使用；外接显示器可使用独显。",
    "discrete": "内屏直连独显，获得完整图形性能；耗电和发热会相应增加。",
}


def read_mode() -> str | None:
    for path in sorted(glob.glob(SYSFS_GLOB)):
        try:
            mode = open(path, encoding="ascii").read().strip()
        except OSError:
            continue
        if mode in MODES:
            return mode
    return None


class GpuModeWindow(Gtk.ApplicationWindow):
    def __init__(self, app: GpuModeApp):
        super().__init__(application=app, title="驯龙高手")
        self.app = app
        self._gpu_busy = False
        self.set_default_size(920, 940)
        self.set_size_request(640, 560)
        self.connect("close-request", self._close)

        header = Gtk.HeaderBar()
        menu = Gio.Menu()
        menu.append("设置与修复", "win.settings")
        menu.append("退出驯龙高手", "app.quit")
        menu_button = Gtk.MenuButton(label="菜单")
        menu_button.set_menu_model(menu)
        header.pack_end(menu_button)
        settings_action = Gio.SimpleAction.new("settings", None)
        settings_action.connect("activate", lambda *_a: self.show_page("settings"))
        self.add_action(settings_action)
        self.set_titlebar(header)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.set_child(root)
        self.root_box = root

        self.tray_warning = Gtk.Label(
            label="托盘暂不可用，窗口暂不隐藏；可在右上角菜单中退出。",
            xalign=0, wrap=True,
        )
        self.tray_warning.add_css_class("status-warn")
        self.tray_warning.set_visible(False)
        self.tray_warning.set_margin_top(8)
        self.tray_warning.set_margin_start(24)
        self.tray_warning.set_margin_end(24)
        root.append(self.tray_warning)

        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_vexpand(True)
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        root.append(self.scroll)

        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.scroll.set_child(self.stack)
        # Settings lives in a stable second page so changing pages never drops
        # an in-flight repair or its results.
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        page.add_css_class("page-root")
        self.stack.add_titled(page, "home", "硬件控制")
        self.maintenance_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        self.maintenance_page.add_css_class("page-root")
        self.maintenance = MaintenancePanel()
        self.maintenance_page.append(self.maintenance)
        self.stack.add_titled(self.maintenance_page, "settings", "设置与修复")
        self.stack.set_visible_child_name("home")
        self.stack.connect("notify::visible-child-name", self._page_changed)
        # Keep both pages reachable with a visible switcher; the menu entry
        # opens the same settings page and remains available from either page.
        self.page_switcher = Gtk.StackSwitcher()
        self.page_switcher.set_stack(self.stack)
        self.page_switcher.set_valign(Gtk.Align.CENTER)
        header.set_title_widget(self.page_switcher)

        # Hero banner
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        hero.add_css_class("hero-banner")
        page.append(hero)
        hero_icon = app_icon_picture(76)
        hero.append(hero_icon)
        hero_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        hero_text.set_valign(Gtk.Align.CENTER)
        hero.append(hero_text)
        heading = Gtk.Label(label="驯龙高手", xalign=0)
        heading.add_css_class("hero-title")
        hero_text.append(heading)
        subtitle = Gtk.Label(
            label="MRID6 硬件控制中心 · 显卡模式、键盘灯与系统修复",
            xalign=0,
            wrap=True,
        )
        subtitle.add_css_class("hero-subtitle")
        hero_text.append(subtitle)

        # Authorization status banner (one password per app launch)
        self.auth_banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.auth_banner.add_css_class("summary-box")
        self.auth_label = Gtk.Label(
            label="首次打开需要输入一次系统密码；授权后本窗口内的调整无需再次输入。",
            xalign=0, wrap=True,
        )
        self.auth_label.set_hexpand(True)
        self.auth_label.add_css_class("page-subtitle")
        self.auth_banner.append(self.auth_label)
        self.auth_button = Gtk.Button(label="授权")
        self.auth_button.add_css_class("suggested-action")
        self.auth_button.connect("clicked", lambda _b: self.app.helper_session.start())
        self.auth_banner.append(self.auth_button)
        self.auth_banner.set_visible(False)
        page.append(self.auth_banner)

        # GPU mode card
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        card.add_css_class("panel-card")
        page.append(card)

        card_heading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        card.append(card_heading)
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_box.set_hexpand(True)
        card_heading.append(title_box)
        card_title = Gtk.Label(label="显卡输出模式", xalign=0)
        card_title.add_css_class("card-title")
        title_box.append(card_title)
        card_subtitle = Gtk.Label(label="选择内屏和外接显示器使用的显卡连接方式。", xalign=0, wrap=True)
        card_subtitle.add_css_class("page-subtitle")
        title_box.append(card_subtitle)
        self.gpu_pill = Gtk.Label(label="读取中…")
        self.gpu_pill.add_css_class("pill")
        self.gpu_pill.set_valign(Gtk.Align.START)
        card_heading.append(self.gpu_pill)

        summary = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        summary.add_css_class("summary-box")
        card.append(summary)
        caption = Gtk.Label(label="当前设置", xalign=0)
        caption.add_css_class("field-label")
        summary.append(caption)
        self.status = Gtk.Label(xalign=0, wrap=True)
        self.status.add_css_class("state-value")
        summary.append(self.status)

        mode_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        mode_label = Gtk.Label(label="显卡模式", xalign=0)
        mode_label.add_css_class("field-label")
        mode_label.set_hexpand(True)
        self.dropdown = Gtk.DropDown.new_from_strings(["混合模式", "独显直连"])
        self.dropdown.set_size_request(200, 36)
        mode_row.append(mode_label)
        mode_row.append(self.dropdown)
        card.append(mode_row)

        self.mode_description = Gtk.Label(xalign=0, wrap=True)
        self.mode_description.add_css_class("page-subtitle")
        card.append(self.mode_description)
        self.dropdown.connect("notify::selected", self._update_description)

        self.restart_note = Gtk.Label(label="切换成功后需要重启电脑才能生效。")
        self.restart_note.set_wrap(True)
        self.restart_note.set_xalign(0)
        self.restart_note.add_css_class("field-label")
        card.append(self.restart_note)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        actions.set_halign(Gtk.Align.END)
        self.apply_button = Gtk.Button(label="应用模式")
        self.apply_button.add_css_class("suggested-action")
        self.apply_button.connect("clicked", self._apply)
        actions.append(self.apply_button)

        self.reboot_button = Gtk.Button(label="立即重启")
        self.reboot_button.add_css_class("destructive-action")
        self.reboot_button.connect("clicked", self._reboot)
        self.reboot_button.set_visible(False)
        actions.append(self.reboot_button)
        card.append(actions)

        # Keyboard light card (reuses the app-wide authorized helper session)
        self.keyboard_light = KeyboardLightPanel(helper_session=app.helper_session)
        page.append(self.keyboard_light)

        footer = Gtk.Label(
            label="设置通过系统授权辅助程序写入并回读确认，不修改其他系统配置。关闭窗口后应用保留在右下角托盘，灯效继续运行；从托盘或右上角菜单退出应用时停止灯效并恢复设置。",
            xalign=0,
            wrap=True,
        )
        footer.add_css_class("footer-note")
        page.append(footer)

        self._update_from_system()
        if self._first_run():
            GLib.idle_add(lambda: (self.show_page("settings"), False)[1])

    @staticmethod
    def _first_run():
        marker = os.path.join(
            os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")),
            "mrid6-module", "settings-seen",
        )
        if os.path.exists(marker):
            return False
        try:
            os.makedirs(os.path.dirname(marker), exist_ok=True)
            with open(marker, "w", encoding="ascii") as stream:
                stream.write("1\n")
        except OSError:
            pass
        return True

    def show_page(self, name):
        if name not in ("home", "settings"):
            return
        self.stack.set_visible_child_name(name)
        self._page_changed()

    def _page_changed(self, *_args):
        self.scroll.get_vadjustment().set_value(0)
        if self.stack.get_visible_child_name() == "settings" and not self.app.quitting:
            self.maintenance.refresh()

    def reset_warning(self):
        self.tray_warning.set_text("托盘暂不可用，窗口暂不隐藏；可在右上角菜单中退出。")
        self.tray_warning.set_visible(False)

    def close_page(self):
        """Called only when the app really quits (tray quit), not on window hide."""
        self.keyboard_light.shutdown()
        self.maintenance.shutdown()

    def _close(self, _window):
        if self.app.quitting:
            return True
        maintenance = getattr(self, "maintenance", None)
        if self.app.tray_available() and not (maintenance is not None and maintenance.is_busy()):
            self.set_visible(False)
        else:
            if maintenance is not None and maintenance.is_busy():
                self.tray_warning.set_text("正在安装或修复，请等待操作完成后再关闭窗口；可在右上角菜单中选择退出。")
                self.tray_warning.set_visible(True)
            elif not self.app.tray_available():
                self.app._start_tray()
                self.tray_warning.set_text("托盘暂不可用，窗口暂不隐藏；可在右上角菜单中退出。")
                self.tray_warning.set_visible(True)
            else:
                self.reset_warning()
        return True

    def _update_auth(self, state: str, error):
        if state == "ready":
            self.auth_banner.set_visible(False)
        elif state == "authorizing":
            self.auth_banner.set_visible(True)
            self.auth_label.set_text("等待系统授权…请在弹出的授权窗口中输入密码。")
            self.auth_button.set_sensitive(False)
        elif state == "failed":
            self.auth_banner.set_visible(True)
            self.auth_label.set_text(f"尚未授权：{error or '授权未完成'}")
            self.auth_button.set_sensitive(True)
        else:
            self.auth_banner.set_visible(False)
            self.auth_button.set_sensitive(True)
        return False

    def _update_description(self, *_args):
        selected = self.dropdown.get_selected()
        mode = "hybrid" if selected == 0 else "discrete"
        self.mode_description.set_text(MODE_DESCRIPTIONS[mode])

    def _set_gpu_pill(self, text: str, ok: bool):
        self.gpu_pill.set_text(text)
        self.gpu_pill.remove_css_class("pill-ok")
        self.gpu_pill.remove_css_class("pill-warn")
        self.gpu_pill.add_css_class("pill-ok" if ok else "pill-warn")

    def _update_from_system(self):
        mode = read_mode()
        self.reboot_button.set_visible(False)
        if mode is None:
            self._set_gpu_pill("未找到接口", False)
            self.status.set_text("未找到显卡模式接口。请确认 bitland-mifs-wmi 驱动已加载。")
            self.dropdown.set_sensitive(False)
            self.apply_button.set_sensitive(False)
            return
        self._set_gpu_pill(MODES[mode], True)
        self.status.set_text(f"已选择：{MODES[mode]}（重启后生效）")
        self.dropdown.set_selected(0 if mode == "hybrid" else 1)
        self._update_description()
        self.dropdown.set_sensitive(True)
        self.apply_button.set_sensitive(True)

    def _apply(self, _button):
        mode = "hybrid" if self.dropdown.get_selected() == 0 else "discrete"
        current = read_mode()
        if current == mode:
            self.reboot_button.set_visible(False)
            self.status.set_text(f"已选择{MODES[mode]}。如果尚未重启，请重启后使设置生效。")
            return
        if not os.path.isfile(HELPER):
            self.reboot_button.set_visible(False)
            self.status.set_text(f"找不到授权辅助程序：{HELPER}\n请重新安装此工具。")
            return
        if self.keyboard_light.effect_session is not None:
            self.status.set_text("灯效正在运行，请先停止灯效再切换显卡模式。")
            return
        if self._gpu_busy:
            return

        self._gpu_busy = True
        self.apply_button.set_sensitive(False)
        self.dropdown.set_sensitive(False)
        self.reboot_button.set_visible(False)
        self._set_gpu_pill("正在等待授权…", False)
        self.status.set_text("正在等待系统授权（只需输入一次密码）…")

        def work():
            error = None
            try:
                self.app.helper_session.wait_ready()
                self.app.helper_session.request("gpu " + mode)
            except (OSError, ValueError, RuntimeError) as exc:
                error = str(exc)
            GLib.idle_add(self._gpu_done, mode, error)

        threading.Thread(target=work, daemon=True).start()

    def _gpu_done(self, mode, error):
        self._gpu_busy = False
        if getattr(self, "_quit_requested", False):
            self.app._finish_quit_when_idle()
            return False
        # Trust the authoritative sysfs readback even if WMI storage returned EIO.
        actual = read_mode()
        if actual == mode:
            self._set_gpu_pill(MODES[mode], True)
            self.status.set_text(f"已设置为{MODES[mode]}。\n请重启电脑使设置生效。")
            self.dropdown.set_selected(0 if mode == "hybrid" else 1)
            self.reboot_button.set_visible(True)
        else:
            detail = (error or "写入失败").strip()
            self.status.set_text(f"未能切换：{detail}")
            if actual:
                self.dropdown.set_selected(0 if actual == "hybrid" else 1)
                self._set_gpu_pill(MODES[actual], True)
            else:
                self._set_gpu_pill("切换失败", False)
            self.reboot_button.set_visible(False)
        self.apply_button.set_sensitive(True)
        self.dropdown.set_sensitive(read_mode() in MODES)
        return False

    def _reboot(self, _button):
        self.reboot_button.set_sensitive(False)
        self.apply_button.set_sensitive(False)
        self.dropdown.set_sensitive(False)
        self.status.set_text("正在请求系统重启…")
        try:
            process = Gio.Subprocess.new(
                ["/usr/bin/systemctl", "reboot"],
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE,
            )
        except GLib.Error as error:
            self.status.set_text(f"无法启动重启命令：{error.message}")
            self.reboot_button.set_sensitive(True)
            self._update_from_system()
            return

        def done(proc, result, _data=None):
            try:
                _ok, stdout, stderr = proc.communicate_utf8_finish(result)
                success = proc.get_successful()
            except GLib.Error as error:
                stdout, stderr, success = "", error.message, False

            if success:
                self.status.set_text("系统已接受重启请求，电脑即将重启…")
                return

            detail = (stderr or stdout or "系统拒绝了重启请求").strip()
            self.status.set_text(f"重启失败：{detail}")
            self.reboot_button.set_sensitive(True)
            self._update_from_system()

        process.communicate_utf8_async(None, None, done, None)


class GpuModeApp(Gtk.Application):
    def __init__(self):
        super().__init__(
            application_id="org.mrid6.GpuModeSwitch",
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self.window = None
        self.tray_process = None
        self._tray_ready = False
        self._tray_output = b""
        self._tray_started = 0.0
        self._tray_timer = None
        self._watcher_present = False
        self._watcher_id = None
        self._work_timer = None
        self._finish_timer = None
        self.helper_session = None
        self.quitting = False
        self._quitting_done = False

    def do_startup(self):
        Gtk.Application.do_startup(self)
        Gtk.Window.set_default_icon_name(APP_ICON_NAME)
        self.helper_session = HelperSession()
        self.helper_session.add_listener(self._on_helper_state)
        self._add_action("quit", self._request_quit)
        self._add_action("show", lambda *_a: self.show_window())
        # A service application that only has hidden windows would otherwise
        # exit as soon as the last window is hidden; keep it alive in the tray.
        self.hold()
        self._watcher_id = Gio.bus_watch_name(
            Gio.BusType.SESSION, "org.kde.StatusNotifierWatcher",
            Gio.BusNameWatcherFlags.NONE,
            self._watcher_appeared, self._watcher_vanished,
        )
        self._tray_timer = GLib.timeout_add_seconds(1, self._check_tray)

    def _watcher_appeared(self, *_args):
        self._watcher_present = True
        if self.window is not None and self.tray_available():
            self.window.tray_warning.set_visible(False)

    def _watcher_vanished(self, *_args):
        self._watcher_present = False
        if self.window is not None:
            self._tray_unavailable()

    def tray_available(self):
        return (
            self._watcher_present and self._tray_ready
            and self.tray_process is not None
            and self.tray_process.poll() is None
        )

    def _tray_unavailable(self):
        if not self.quitting:
            self.show_window()
            self.window.tray_warning.set_visible(True)

    def _check_tray(self):
        if self.quitting:
            self._tray_timer = None
            return False
        proc = self.tray_process
        if proc is None:
            return True
        if proc.poll() is not None:
            self._stop_tray()
            self._tray_unavailable()
            return True
        if not self._tray_ready:
            try:
                chunk = os.read(proc.stdout.fileno(), 256)
            except BlockingIOError:
                chunk = b""
            except (OSError, ValueError):
                chunk = b""
            self._tray_output += chunk
            if b"READY\n" in self._tray_output.splitlines(keepends=True):
                self._tray_ready = True
                self._tray_output = b""
                if self.window is not None:
                    self.window.tray_warning.set_visible(not self._watcher_present)
            elif time.monotonic() - self._tray_started > 10 or len(self._tray_output) > 1024:
                self._stop_tray()
                self._tray_unavailable()
        return True

    def _start_tray(self):
        if self.quitting:
            return
        if self.tray_process is not None and self.tray_process.poll() is None:
            return
        self._stop_tray()
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tray-app.py")
        if not os.path.isfile(script):
            self._tray_unavailable()
            return
        try:
            # tray-app.py needs GTK3/AppIndicator, so it runs in its own
            # interpreter instead of being imported into this GTK4 process.
            self.tray_process = subprocess.Popen(
                [sys.executable, script], stdout=subprocess.PIPE, bufsize=0,
            )
            os.set_blocking(self.tray_process.stdout.fileno(), False)
            self._tray_started = time.monotonic()
        except OSError:
            self._stop_tray()
            self._tray_unavailable()

    def _add_action(self, name: str, callback):
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", lambda *_args: callback())
        self.add_action(action)

    def _on_helper_state(self, state, error):
        GLib.idle_add(self._ui_auth_state, state, error)

    def _ui_auth_state(self, state, error):
        if self.window is not None:
            self.window._update_auth(state, error)
        return False

    def show_window(self):
        if self.quitting:
            return
        if self.window is None:
            install_style()
            self.window = GpuModeWindow(self)
        if self.helper_session is not None:
            self.window._update_auth(self.helper_session.state, self.helper_session.error)
        self.window.present()

    def do_activate(self):
        if self.quitting:
            return
        if (
            self.helper_session is not None
            and self.helper_session.state in ("idle", "failed")
        ):
            # First open requests the one-time authorization; reopening after a
            # cancelled/failed prompt is the natural retry.
            self.helper_session.start()
        self._start_tray()
        self.show_window()

    def do_command_line(self, command_line):
        args = list(command_line.get_arguments())[1:]
        if args and args[0] in ("--quit", "quit"):
            self._request_quit()
            return 0
        self.do_activate()
        return 0

    def _stop_tray(self):
        proc, self.tray_process = self.tray_process, None
        self._tray_ready = False
        self._tray_output = b""
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        if proc is not None and proc.stdout is not None:
            proc.stdout.close()

    def _request_quit(self):
        if self.quitting:
            return
        self.quitting = True
        if self._tray_timer is not None:
            GLib.source_remove(self._tray_timer)
            self._tray_timer = None
        self._stop_tray()
        if self.helper_session is not None and self.helper_session.state != "ready":
            # This also cancels pending fixed-color applies and effect starts,
            # rather than leaving them waiting for the authorization timeout.
            self.helper_session.close()
        if self.window is not None:
            panel = self.window.keyboard_light
            self.window.close_page()
            if self.window._gpu_busy:
                # Let the in-flight GPU write finish; _gpu_done continues with
                # the keyboard stop/restore and final teardown.  An open auth
                # prompt is cancelled instead of leaving a hidden app waiting.
                self.window._quit_requested = True
                return
            # In case the user closes the tray while a busy apply/effect start
            # is in flight, let its GLib completion run before final teardown.
            if getattr(self.window, "maintenance", None) is not None:
                panel.wait_for_idle_and_then(self._finish_quit_when_repaired)
            else:
                panel.wait_for_idle_and_then(self._finish_quit)
        else:
            self._finish_quit()

    def _finish_quit_when_repaired(self):
        if self._quitting_done:
            return
        maintenance = getattr(self.window, "maintenance", None)
        if maintenance is not None and maintenance.is_busy():
            # Do not abandon an installer or privileged repair halfway through.
            # It still reports its own result, and the app exits right after.
            if self._finish_timer is None:
                self._finish_timer = GLib.timeout_add(500, self._check_repair_quit)
            return
        self._finish_quit()

    def _check_repair_quit(self):
        self._finish_timer = None
        self._finish_quit_when_repaired()
        return False

    def _finish_quit_when_idle(self):
        if self._quitting_done:
            return
        if self.window is not None:
            self.window.keyboard_light.wait_for_idle_and_then(self._finish_quit_when_repaired)
        else:
            self._finish_quit()

    def _finish_quit(self):
        if self._quitting_done:
            return
        self._quitting_done = True
        if self._finish_timer is not None:
            GLib.source_remove(self._finish_timer)
            self._finish_timer = None
        if self._watcher_id is not None:
            Gio.bus_unwatch_name(self._watcher_id)
            self._watcher_id = None
        self.release()
        if self.helper_session is not None:
            # Closing stdin makes the helper exit; any active stream was
            # already stopped and restored above.
            self.helper_session.close()
        if self.window is not None:
            self.window.destroy()
            self.window = None
        self.quit()


def main(argv=None):
    app = GpuModeApp()
    args = argv if argv is not None else sys.argv
    return app.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
