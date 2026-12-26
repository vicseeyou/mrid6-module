"""Keyboard light card for the MRID6 desktop apps.

The card reads sysfs directly and applies changes through the app-wide
authorized helper session.  It never writes sysfs from the unprivileged UI.
"""

from __future__ import annotations

import glob
import os
import threading

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk
from keyboard_effects import EffectSession, _Cancelled

GUID = "B60BFB48-3E5B-49E4-A0E9-8CFFE1B3434B"
CONTROL_GLOB = f"/sys/bus/wmi/devices/{GUID}*"
LED_PATH = "/sys/class/leds/bitland-mifs-wmi::kbd_backlight"
HELPER = "/usr/lib/mrid6-module/mrid6-gpu-mode-helper.py"
MODE_FIXED = "fixed"
MODE_LABELS = {
    "off": "关闭",
    "cyclic": "固件循环模式",
    "fixed": "固定颜色",
    "custom": "固件自定义模式",
}
BRIGHTNESS_LABELS = {0: "关闭", 1: "低", 2: "中", 3: "高"}


def read_text(path: str | None) -> str | None:
    if not path:
        return None
    try:
        with open(path, encoding="ascii") as stream:
            return stream.read().strip()
    except OSError:
        return None


def control_path(name: str) -> str | None:
    for device in sorted(glob.glob(CONTROL_GLOB)):
        path = os.path.join(device, name)
        if os.path.isfile(path):
            return path
    return None


def read_color(path: str | None) -> tuple[int, int, int]:
    value = read_text(path)
    if value:
        parts = value.split()
        if len(parts) == 3:
            try:
                return tuple(max(0, min(255, int(part))) for part in parts)
            except ValueError:
                pass
    return 255, 255, 255


def rgba_for(red: int, green: int, blue: int) -> Gdk.RGBA:
    color = Gdk.RGBA()
    color.red = red / 255.0
    color.green = green / 255.0
    color.blue = blue / 255.0
    color.alpha = 1.0
    return color


def rgb_from_rgba(color: Gdk.RGBA) -> tuple[int, int, int]:
    return (
        round(max(0.0, min(1.0, color.red)) * 255),
        round(max(0.0, min(1.0, color.green)) * 255),
        round(max(0.0, min(1.0, color.blue)) * 255),
    )


class KeyboardLightPanel(Gtk.Box):
    def __init__(self, helper_session=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.add_css_class("panel-card")
        self.helper_session = helper_session
        self.busy = False
        self.reading = False
        self.closed = False
        self.timer = None
        self.keep_message = False
        self.dirty = False
        self.syncing = False
        self.controls_enabled = False
        self.available = False
        self.effect_session = None
        self._on_stopped = None
        self.mode_path = control_path("kb_mode")
        self.color_path = control_path("kb_color")
        self.brightness_path = os.path.join(LED_PATH, "brightness")

        heading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.append(heading)
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_box.set_hexpand(True)
        heading.append(title_box)
        title = Gtk.Label(label="键盘灯", xalign=0)
        title.add_css_class("card-title")
        title_box.append(title)
        subtitle = Gtk.Label(label="调整灯光颜色与亮度后统一应用。", xalign=0, wrap=True)
        subtitle.add_css_class("page-subtitle")
        title_box.append(subtitle)
        self.pill = Gtk.Label(label="读取中…")
        self.pill.add_css_class("pill")
        self.pill.set_valign(Gtk.Align.START)
        heading.append(self.pill)

        self.availability = Gtk.Label(label="正在读取键盘灯状态…", xalign=0, wrap=True)
        self.availability.add_css_class("page-subtitle")
        self.availability.set_visible(False)
        self.append(self.availability)

        summary = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        summary.set_homogeneous(True)
        self.append(summary)
        mode_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        mode_box.add_css_class("summary-box")
        summary.append(mode_box)
        mode_caption = Gtk.Label(label="当前模式", xalign=0)
        mode_caption.add_css_class("field-label")
        mode_box.append(mode_caption)
        self.mode_label = Gtk.Label(label="—", xalign=0)
        self.mode_label.add_css_class("state-value")
        mode_box.append(self.mode_label)
        brightness_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        brightness_box.add_css_class("summary-box")
        summary.append(brightness_box)
        brightness_caption = Gtk.Label(label="当前亮度", xalign=0)
        brightness_caption.add_css_class("field-label")
        brightness_box.append(brightness_caption)
        self.brightness_label = Gtk.Label(label="—", xalign=0)
        self.brightness_label.add_css_class("state-value")
        brightness_box.append(self.brightness_label)

        mode_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        mode_title = Gtk.Label(label="颜色模式", xalign=0)
        mode_title.add_css_class("field-label")
        mode_title.set_hexpand(True)
        mode_value = Gtk.Label(label="固定颜色", xalign=1)
        mode_value.add_css_class("state-value")
        mode_row.append(mode_title)
        mode_row.append(mode_value)
        self.append(mode_row)
        mode_note = Gtk.Label(
            label="单区 RGB：整块键盘统一变色。软件灯效在后台继续运行，点击“停止并恢复”或退出右下角托盘部件后才恢复启动前的设置；关闭背光请选择亮度 0。",
            xalign=0,
            wrap=True,
        )
        mode_note.add_css_class("page-subtitle")
        self.append(mode_note)

        self.brightness_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        brightness_title = Gtk.Label(label="亮度", xalign=0)
        brightness_title.add_css_class("field-label")
        brightness_title.set_hexpand(True)
        self.brightness_combo = Gtk.DropDown.new_from_strings(["关闭（0）", "低（1）", "中（2）", "高（3）"])
        self.brightness_combo.set_size_request(180, 36)
        self.brightness_row.append(brightness_title)
        self.brightness_row.append(self.brightness_combo)
        self.append(self.brightness_row)

        self.color_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        color_title = Gtk.Label(label="灯光颜色", xalign=0)
        color_title.add_css_class("field-label")
        color_title.set_hexpand(True)
        self.color_button = Gtk.ColorDialogButton.new(Gtk.ColorDialog())
        self.color_button.set_size_request(64, 36)
        self.color_row.append(color_title)
        self.color_row.append(self.color_button)
        self.append(self.color_row)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        footer.set_halign(Gtk.Align.FILL)
        self.message = Gtk.Label(label="", xalign=0, wrap=True, selectable=True)
        self.message.set_hexpand(True)
        self.message.add_css_class("page-subtitle")
        self.message.set_visible(False)
        footer.append(self.message)
        self.apply_button = Gtk.Button(label="应用键盘灯")
        self.apply_button.add_css_class("suggested-action")
        self.apply_button.connect("clicked", self._apply)
        self.apply_button.set_valign(Gtk.Align.CENTER)
        footer.append(self.apply_button)
        self.append(footer)

        effect_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        effect_title = Gtk.Label(label="软件灯效", xalign=0)
        effect_title.add_css_class("field-label")
        effect_title.set_hexpand(True)
        self.effect_mode = Gtk.DropDown.new_from_strings(["颜色循环", "系统声音响应"])
        self.effect_mode.set_size_request(180, 36)
        self.effect_mode.connect("notify::selected", self._effect_mode_changed)
        effect_row.append(effect_title)
        effect_row.append(self.effect_mode)
        self.append(effect_row)
        effect_note = Gtk.Label(
            label="选择灯效和参数后启动；主窗口关闭或隐藏后灯效仍在后台运行，停止灯效或退出托盘部件时才恢复原设置。",
            xalign=0,
            wrap=True,
        )
        effect_note.add_css_class("page-subtitle")
        self.append(effect_note)
        settings = Gtk.Box(spacing=12)
        self.period_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        period_label = Gtk.Label(label="循环周期（秒）", xalign=0)
        period_label.add_css_class("field-label")
        self.period_box.append(period_label)
        self.effect_period = Gtk.SpinButton.new_with_range(2, 60, 1)
        self.effect_period.set_value(14)
        self.period_box.append(self.effect_period)
        self.gain_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        gain_label = Gtk.Label(label="声音灵敏度（倍）", xalign=0)
        gain_label.add_css_class("field-label")
        self.gain_box.append(gain_label)
        self.effect_gain = Gtk.SpinButton.new_with_range(0.5, 10, 0.5)
        self.effect_gain.set_value(3)
        self.gain_box.append(self.effect_gain)
        settings.append(self.period_box)
        settings.append(self.gain_box)
        self.append(settings)
        self._effect_mode_changed()
        effects_actions = Gtk.Box(spacing=12)
        self.effect_start = Gtk.Button(label="启动灯效")
        self.effect_stop = Gtk.Button(label="停止并恢复")
        self.effect_stop.set_sensitive(False)
        self.effect_start.connect("clicked", self._start_effect)
        self.effect_stop.connect("clicked", self._stop_effect)
        effects_actions.append(self.effect_start)
        effects_actions.append(self.effect_stop)
        self.append(effects_actions)
        note = Gtk.Label(label="声音响应按音量、频段和低频起伏变色/变亮，不识别具体音符；静音时保留可见微光，不会熄灭或接近全黑。仅采集默认输出 monitor，不采集麦克风或保存音频。切换播放设备后请重启灯效。灯光写入只在打开应用时授权一次，之后调整无需重复输入密码。", xalign=0, wrap=True)
        note.add_css_class("page-subtitle")
        self.append(note)

        self._apply_sensitivity()
        self.brightness_combo.connect("notify::selected", self._mark_dirty)
        self.color_button.connect("notify::rgba", self._mark_dirty)
        self.refresh()
        GLib.idle_add(self._start_polling)

    def _start_polling(self):
        if not self.closed and self.timer is None:
            self.timer = GLib.timeout_add_seconds(1, self._poll)
        return False

    def shutdown(self):
        """Stop timers/UI work.  The running effect is stopped separately."""
        self.closed = True
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None

    def stop_effect_and_then(self, callback):
        """Stop the effect (restoring the snapshot), then call callback on GLib."""
        if self.effect_session is None:
            callback()
            return
        self._on_stopped = callback
        self.effect_session.stop()

    def wait_for_idle_and_then(self, callback):
        """Quit only after any effect restore has finished.

        If a short apply/start is still in flight, wait for its GLib completion
        first instead of closing the helper session underneath it.
        """
        if self.effect_session is not None:
            self.stop_effect_and_then(callback)
        elif self.busy:
            self._on_stopped = callback
        else:
            callback()

    def _mark_dirty(self, *_args):
        if not self.syncing:
            self.dirty = True
            self._apply_sensitivity()

    def _apply_sensitivity(self):
        enabled = self.controls_enabled and not self.busy
        has_led = self.available and bool(self.mode_path and self.color_path)
        self.brightness_combo.set_sensitive(enabled and bool(self.brightness_path))
        self.apply_button.set_sensitive(enabled and has_led)
        active = self.effect_session is not None
        self.effect_start.set_sensitive(enabled and has_led and not active)
        self.effect_stop.set_sensitive(active)
        index = self.brightness_combo.get_selected()
        self.color_button.set_sensitive(
            enabled and 0 <= index <= 3 and index != 0
        )
        self.effect_mode.set_sensitive(enabled)
        self.effect_period.set_sensitive(enabled)
        self.effect_gain.set_sensitive(enabled)

    def _poll(self):
        if not self.closed and not self.busy and self.effect_session is None:
            self.refresh(sync_controls=False)
        return True

    def refresh(self, sync_controls: bool = True):
        if self.closed or self.reading or self.busy:
            return False
        if sync_controls:
            self.dirty = False
        self.reading = True

        def work():
            mode = read_text(self.mode_path)
            brightness_text = read_text(self.brightness_path)
            color = read_color(self.color_path)
            GLib.idle_add(self._render, mode, brightness_text, color, sync_controls)

        threading.Thread(target=work, daemon=True).start()
        return False

    def _set_pill(self, text: str, ok: bool):
        self.pill.set_text(text)
        self.pill.remove_css_class("pill-ok")
        self.pill.remove_css_class("pill-warn")
        self.pill.add_css_class("pill-ok" if ok else "pill-warn")

    def _render(self, mode, brightness_text, color, sync_controls: bool = True):
        self.reading = False
        if self.closed or self.busy:
            return False
        available = mode is not None and brightness_text is not None
        self.available = available
        if not available:
            self._set_pill("未找到接口", False)
            self.availability.set_text("未找到 MRID6 键盘灯接口。请确认 bitland_mifs_wmi 驱动已加载。")
            self.availability.set_visible(True)
            self.mode_label.set_text("—")
            self.brightness_label.set_text("—")
            if sync_controls or not self.dirty:
                self._sync_controls(mode=None, brightness=None, color=color, enabled=False)
            self.message.set_visible(False)
            return False

        try:
            brightness = max(0, min(3, int(brightness_text)))
        except ValueError:
            brightness = 0
        self._set_pill("已连接", True)
        self.availability.set_visible(False)
        if brightness == 0:
            self.mode_label.set_text("关闭（亮度 0）")
        else:
            self.mode_label.set_text(MODE_LABELS.get(mode, mode))
        self.brightness_label.set_text(
            f"{BRIGHTNESS_LABELS.get(brightness, str(brightness))}（{brightness}/3）"
        )
        if sync_controls or not self.dirty:
            self._sync_controls(mode=mode, brightness=brightness, color=color, enabled=True)
        else:
            self.controls_enabled = True
            self._apply_sensitivity()
        if not self.keep_message:
            self.message.set_visible(False)
        return False

    def _sync_controls(self, *, mode, brightness, color, enabled):
        self.syncing = True
        try:
            self.controls_enabled = enabled
            if brightness is not None:
                self.brightness_combo.set_selected(brightness)
            if color is not None:
                self.color_button.set_rgba(rgba_for(*color))
            self._apply_sensitivity()
        finally:
            self.syncing = False
        if enabled:
            self.dirty = False

    def _apply(self, _button):
        if self.busy or self.closed or self.effect_session:
            return
        brightness_index = self.brightness_combo.get_selected()
        if not 0 <= brightness_index <= 3:
            self._show_message("未能读取键盘灯亮度。", warning=True)
            return
        brightness = str(brightness_index)
        red, green, blue = rgb_from_rgba(self.color_button.get_rgba())
        if self.helper_session is None:
            self._show_message("授权会话不可用，请退出应用后重新打开。", warning=True)
            return
        if not os.path.isfile(HELPER):
            self._show_message(f"找不到授权辅助程序：{HELPER}\n请重新安装此应用。", warning=True)
            return

        command = "led-apply %s %s %d %d %d" % (
            MODE_FIXED, brightness, red, green, blue
        )
        self.busy = True
        self._apply_sensitivity()
        self.message.set_visible(False)
        self.availability.set_text("正在等待系统授权…")
        self.availability.set_visible(True)

        def work():
            error = None
            try:
                self.helper_session.wait_ready()
                self.helper_session.request(command)
            except (OSError, ValueError, RuntimeError) as exc:
                error = str(exc)
            GLib.idle_add(self._completed, error)

        threading.Thread(target=work, daemon=True).start()

    def _start_effect(self, _button):
        if self.busy or self.closed or self.effect_session:
            return
        # Do not silently discard pending fixed-color edits.
        if self.dirty:
            self._show_message("请先应用颜色和亮度，再启动灯效。", warning=True)
            return
        if self.helper_session is None:
            self._show_message("授权会话不可用，请退出应用后重新打开。", warning=True)
            return
        try:
            session = EffectSession(
                "cycle" if self.effect_mode.get_selected() == 0 else "audio",
                self.brightness_combo.get_selected(), self.effect_period.get_value(),
                self.effect_gain.get_value(),
                lambda error: GLib.idle_add(self._effect_finished, error),
                helper_session=self.helper_session,
            )
        except ValueError as exc:
            self._show_message(str(exc), warning=True)
            return
        self.effect_session = session
        self.busy = True
        self._apply_sensitivity()
        self._show_message("正在启动灯效；停止后恢复原设置。")
        session.start()

    def _effect_mode_changed(self, *_args):
        is_cycle = self.effect_mode.get_selected() == 0
        self.period_box.set_visible(is_cycle)
        self.gain_box.set_visible(not is_cycle)

    def _stop_effect(self, _button):
        if self.effect_session:
            self.effect_session.stop()
            self.effect_stop.set_sensitive(False)
            self._show_message("正在停止并恢复原设置…")

    def _effect_finished(self, error):
        self.effect_session = None
        self.busy = False
        callback, self._on_stopped = self._on_stopped, None
        if callback is not None:
            callback()
            return False
        if not self.closed:
            self._apply_sensitivity()
            self._show_message(error or "灯效已停止，启动前的设置已恢复。", warning=bool(error))
            self.refresh()
        return False

    def _show_message(self, text: str, *, warning: bool = False, keep_visible: bool = True):
        self.message.set_text(text)
        self.message.set_visible(True)
        self.message.remove_css_class("status-ok")
        self.message.remove_css_class("status-warn")
        self.message.add_css_class("status-warn" if warning else "status-ok")
        self.keep_message = keep_visible

    def _completed(self, error):
        self.busy = False
        callback, self._on_stopped = self._on_stopped, None
        if callback is not None:
            callback()
            return False
        if self.closed:
            return False
        self.availability.set_visible(False)
        if error:
            self._show_message(f"未能应用：{error}", warning=True, keep_visible=True)
            self._apply_sensitivity()
            self.refresh(sync_controls=False)
        else:
            self._show_message("键盘灯设置已应用。", keep_visible=True)
            self._apply_sensitivity()
            self._render(
                read_text(self.mode_path),
                read_text(self.brightness_path),
                read_color(self.color_path),
            )
        return False
