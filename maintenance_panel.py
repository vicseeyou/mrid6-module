"""Settings and repair page for 驯龙高手; does not assume prior repairs exist."""

from __future__ import annotations

import threading

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from system_maintenance import (
    APP_VERSION,
    ITEM_BY_ID,
    ITEMS,
    check_for_update,
    collect_statuses,
    describe_selection,
    detect_wireless_interfaces,
    run_app_update,
    root_toolkit_ready,
    run_repairs,
    validate_selection,
)


class MaintenancePanel(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.closed = False
        self.busy = False
        self.reading = False
        self.update_checking = False
        self.update_running = False
        self.update_installed = False
        self.update_checked_once = False
        self.update_status = {"state": "idle", "text": "尚未检查", "detail": ""}
        self.checkboxes = {}
        self.rows = {}
        self.statuses = {}
        self.wifi_names = []

        heading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.append(heading)
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_box.set_hexpand(True)
        heading.append(title_box)
        title = Gtk.Label(label="系统修复与安装", xalign=0)
        title.add_css_class("card-title")
        title_box.append(title)
        subtitle = Gtk.Label(
            label="首次装好系统后可在这里安装并启用各组件，在应用或内核升级后重新检查。内核驱动只为当前正在运行的内核构建；如果内核刚升级，请先重启进入新内核，再检查并按需点击“修复内核驱动”。只运行随软件包安装的固定组件，不执行自定义命令。第一次打开会自动勾选需要处理的项目。",
            xalign=0, wrap=True,
        )
        subtitle.add_css_class("page-subtitle")
        title_box.append(subtitle)

        self.status_label = Gtk.Label(label="正在检查…", xalign=0, wrap=True)
        self.status_label.add_css_class("field-label")
        self.status_label.set_hexpand(True)
        self.append(self.status_label)

        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.append(toolbar)
        self.refresh_button = Gtk.Button(label="重新检查")
        self.refresh_button.connect("clicked", lambda _b: self.refresh())
        toolbar.append(self.refresh_button)
        self.select_all_button = Gtk.Button(label="全选")
        self.select_all_button.set_tooltip_text("选择或取消选择全部安装与修复项目")
        self.select_all_button.connect("clicked", lambda _b: self._toggle_all())
        toolbar.append(self.select_all_button)

        self.update_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.update_card.add_css_class("panel-card")
        update_heading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.update_card.append(update_heading)
        update_title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        update_title_box.set_hexpand(True)
        update_heading.append(update_title_box)
        update_title = Gtk.Label(label="应用更新", xalign=0)
        update_title.add_css_class("card-title")
        update_title_box.append(update_title)
        update_subtitle = Gtk.Label(
            label="从项目的 GitHub Releases 检查“驯龙高手”软件包的最新正式版本；只更新本软件包，不修改其他系统配置。",
            xalign=0, wrap=True,
        )
        update_subtitle.add_css_class("page-subtitle")
        update_title_box.append(update_subtitle)
        self.update_pill = Gtk.Label(label=self.update_status["text"])
        self.update_pill.add_css_class("pill")
        self.update_pill.set_valign(Gtk.Align.START)
        update_heading.append(self.update_pill)
        self.update_current = Gtk.Label(label=f"当前运行版本：{APP_VERSION}", xalign=0, wrap=True)
        self.update_current.add_css_class("field-label")
        self.update_card.append(self.update_current)
        self.update_detail = Gtk.Label(label="打开本页后会自动检查更新，也可以手动点击“检查更新”。", xalign=0, wrap=True)
        self.update_detail.add_css_class("field-label")
        self.update_card.append(self.update_detail)
        self.update_notes = Gtk.Label(label="", xalign=0, wrap=True, selectable=True)
        self.update_notes.add_css_class("page-subtitle")
        self.update_notes.set_visible(False)
        self.update_card.append(self.update_notes)
        update_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        update_buttons.set_halign(Gtk.Align.END)
        self.update_card.append(update_buttons)
        self.update_check_button = Gtk.Button(label="检查更新")
        self.update_check_button.connect("clicked", lambda _b: self.check_updates(manual=True))
        update_buttons.append(self.update_check_button)
        self.update_install_button = Gtk.Button(label="安装更新")
        self.update_install_button.add_css_class("suggested-action")
        self.update_install_button.set_sensitive(False)
        self.update_install_button.connect("clicked", lambda _b: self._request_update())
        update_buttons.append(self.update_install_button)
        self.append(self.update_card)

        for item in ITEMS:
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            row.add_css_class("summary-box")
            row.add_css_class("repair-row")
            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.append(top)
            check = Gtk.CheckButton(label=item["title"])
            check.set_hexpand(True)
            check.connect("toggled", lambda *_a: self._selection_changed())
            top.append(check)
            self.checkboxes[item["id"]] = check
            if item["id"] == "kernel-dkms":
                self.kernel_repair_button = Gtk.Button(label="修复内核驱动")
                self.kernel_repair_button.set_tooltip_text("只为当前正在运行的内核重新构建并安装驱动，不自动重启")
                self.kernel_repair_button.connect("clicked", lambda _b: self._request_kernel_repair())
                self.kernel_repair_button.set_sensitive(False)
                top.append(self.kernel_repair_button)
            state = Gtk.Label(label="检查中…", xalign=1)
            state.add_css_class("pill")
            top.append(state)
            description = Gtk.Label(label=item["description"], xalign=0, wrap=True)
            description.add_css_class("page-subtitle")
            row.append(description)
            detail = Gtk.Label(label="", xalign=0, wrap=True)
            detail.add_css_class("field-label")
            detail.set_visible(False)
            row.append(detail)
            self.append(row)
            self.rows[item["id"]] = (row, state, detail)

        self.wifi_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        wifi_label = Gtk.Label(label="上游 Wi‑Fi 网卡", xalign=0)
        wifi_label.add_css_class("field-label")
        self.wifi_box.append(wifi_label)
        self.wifi_dropdown = Gtk.DropDown.new_from_strings(["正在检测…"])
        self.wifi_dropdown.set_hexpand(True)
        self.wifi_dropdown.set_sensitive(False)
        self.wifi_box.append(self.wifi_dropdown)
        self.wifi_box.set_visible(False)
        self.append(self.wifi_box)

        self.confirm = Gtk.Label(label="", xalign=0, wrap=True)
        self.confirm.add_css_class("status-warn")
        self.confirm.set_visible(False)
        self.append(self.confirm)

        self.install_button = Gtk.Button(label="安装所选修复")
        self.install_button.add_css_class("suggested-action")
        self.install_button.set_halign(Gtk.Align.START)
        self.install_button.set_sensitive(False)
        self.install_button.set_tooltip_text("选择至少一项修复")
        self.install_button.connect("clicked", lambda _b: self._request_run())
        self.append(self.install_button)

        self.message = Gtk.Label(label="", xalign=0, yalign=0, wrap=True, selectable=True)
        self.message.add_css_class("summary-box")
        self.message.set_visible(False)
        self.append(self.message)

        self.pending = False
        self.confirm_dialog = None
        self.result_dialog = None
        self._sync_select_all()
        self._update_update_buttons()
        self.refresh()

    def _set_message(self, text, *, warning=False):
        self.message.set_text(text)
        self.message.set_visible(bool(text))
        self.message.remove_css_class("status-ok")
        self.message.remove_css_class("status-warn")
        self.message.add_css_class("status-warn" if warning else "status-ok")

    def is_busy(self):
        return self.busy or self.update_running

    def _update_update_buttons(self):
        blocked = self.busy or self.update_running or self.reading
        self.update_check_button.set_sensitive(not blocked and not self.update_checking)
        available = (self.update_status.get("state") == "available"
                     and not self.update_installed)
        self.update_install_button.set_sensitive(available and not blocked)
        if self.update_running:
            tip = "正在下载、校验并安装更新，请等待完成"
        elif self.busy or self.reading:
            tip = "正在执行其他操作，请等待完成"
        elif self.update_installed:
            tip = "更新已安装，请重新打开“驯龙高手”"
        elif not available:
            tip = "尚未发现可安装的新版本"
        else:
            tip = "下载前会再次校验大小和 SHA256，然后请求管理员授权安装"
        self.update_install_button.set_tooltip_text(tip)

    def _render_update_status(self, result):
        self.update_status = result
        state = result.get("state", "error")
        self.update_pill.set_text(result.get("text", "检查更新"))
        self.update_pill.remove_css_class("pill-ok")
        self.update_pill.remove_css_class("pill-warn")
        self.update_pill.add_css_class("pill-ok" if state in ("latest", "idle") else "pill-warn")
        self.update_detail.set_text(result.get("detail") or "")
        notes = result.get("notes") or ""
        self.update_notes.set_text(notes)
        self.update_notes.set_visible(bool(notes))
        self._update_update_buttons()

    def check_updates(self, *, manual=False):
        if self.closed or self.update_checking or self.update_running:
            return False
        if manual and (self.busy or self.update_running):
            return False
        self.update_checking = True
        self._update_update_buttons()
        if manual:
            self.update_detail.set_text("正在检查更新…")
            self.update_pill.set_text("正在检查…")

        def work():
            try:
                result = check_for_update(APP_VERSION)
            except Exception as exc:
                result = {"state": "error", "text": "无法检查更新", "detail": str(exc)}
            GLib.idle_add(self._update_check_finished, result)

        threading.Thread(target=work, daemon=True).start()
        return False

    def _update_check_finished(self, result):
        self.update_checking = False
        if self.closed:
            return False
        self.update_checked_once = True
        self._render_update_status(result)
        if self.update_status.get("state") == "available":
            self.status_label.set_text(
                "发现新版本：" + self.update_status.get("version", "")
                + "；可在上方“应用更新”卡片中点击“安装更新”。"
            )
        return False

    def _update_action_blocked(self):
        return (self.closed or self.busy or self.update_running or self.update_checking
                or self.pending)

    def _request_update(self):
        if self._update_action_blocked():
            return
        if self.update_status.get("state") != "available" or self.update_installed:
            self._set_message("未发现可安装的新版本；请先点击“检查更新”。", warning=True)
            return
        if not root_toolkit_ready():
            self._set_message(
                "缺少随应用安装的根权限修复组件，无法执行应用更新；请先安装“驯龙高手”软件包。",
                warning=True,
            )
            return
        self._close_result()
        self.confirm_dialog = Gtk.Window(transient_for=self.get_root(), modal=True, title="确认安装应用更新")
        self.confirm_dialog.set_default_size(600, 340)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        content.add_css_class("page-root")
        self.confirm_dialog.set_child(content)
        target = self.update_status.get("version", "")
        size = self.update_status.get("size", 0)
        size_text = (f"（{size / 1024:.0f} KiB）" if size else "")
        heading = Gtk.Label(
            label=f"将把“驯龙高手”从 {APP_VERSION} 更新到 {target}。", xalign=0, wrap=True,
        )
        heading.add_css_class("card-title")
        content.append(heading)
        notes = self.update_status.get("notes") or ""
        detail = (
            f"下载地址固定为项目 GitHub Releases 的附件；下载后会校验版本、文件大小、SHA256 和包内元数据，"
            f"通过后由 pacman 安装{size_text}。\n"
            "更新只会替换本软件包及其 root 修复组件；不会切换显卡模式、卸载驱动或重启电脑。"
            "安装完成后需要关闭并重新打开“驯龙高手”，并按提示注销重新登录或重启 Plasma。\n"
            "需要时会在授权窗口请求一次管理员密码。"
        )
        if notes:
            detail = "更新说明：\n" + notes + "\n\n" + detail
        note = Gtk.Label(label=detail, xalign=0, yalign=0, wrap=True)
        content.append(note)
        buttons = Gtk.Box(spacing=10)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: self._close_confirm())
        go = Gtk.Button(label="确认并安装")
        go.add_css_class("suggested-action")
        go.connect("clicked", lambda _b: self._confirm_update())
        buttons.append(cancel)
        buttons.append(go)
        content.append(buttons)
        self.confirm_dialog.connect("close-request", lambda *_a: self._close_confirm() or True)
        self.confirm_dialog.present()

    def _confirm_update(self):
        self._close_confirm()
        self._start_update()

    def _start_update(self):
        if self._update_action_blocked():
            return
        self.update_running = True
        self._set_busy(True)
        self._set_message("正在准备更新…")
        self.status_label.set_text("正在下载、校验并安装应用更新，请稍候…")
        self._update_update_buttons()

        def work():
            def progress(text):
                GLib.idle_add(self._progress_from_thread, text)
            try:
                ok, output = run_app_update(progress=progress)
                error = None
            except Exception as exc:
                ok, output, error = False, str(exc), str(exc)
            GLib.idle_add(self._update_finished, ok, output, error)

        threading.Thread(target=work, daemon=True).start()

    def _update_finished(self, ok, output, error):
        self.update_running = False
        if ok:
            self.update_installed = True
        self.busy = False
        if self.closed:
            return False
        text = output or error or ("应用更新已完成。" if ok else "应用更新未完成，请重试。")
        if ok:
            self._render_update_status({
                "state": "available", "text": "更新已安装", "detail": text,
                "version": self.update_status.get("version", ""),
            })
        self._set_message(text, warning=not ok)
        self.status_label.set_text("已执行应用更新；请查看下方结果。")
        self._show_result(text, not ok)
        self._set_busy(False)
        self._update_update_buttons()
        return False

    def _render_status(self, ident, result):
        _row, pill, detail = self.rows[ident]
        pill.set_text(result["text"])
        pill.remove_css_class("pill-ok")
        pill.remove_css_class("pill-warn")
        ok = result["state"] == "ok"
        pill.add_css_class("pill-ok" if ok else "pill-warn")
        detail.set_text(result.get("detail") or "")
        detail.set_visible(bool(result.get("detail")))
        self.rows[ident][0].set_tooltip_text(result.get("detail") or None)

    def _apply_statuses(self, statuses):
        self.reading = False
        if self.closed:
            return False
        self.statuses = statuses
        for ident, result in statuses.items():
            self._render_status(ident, result)
        unavailable = [ITEM_BY_ID[ident]["title"] for ident, result in statuses.items()
                       if result["state"] == "unavailable"]
        # Keep the default selection on items that need work, so the first
        # install can be completed with one confirmation and optional upgrade
        # items are not reinstalled unnecessarily.
        self._preselect_pending()
        self.status_label.set_text(
            "部分项目暂不可用：" + "、".join(unavailable) if unavailable
            else "已检查当前状态：绿色为已就绪，橙色为需要处理；已勾选需要处理的项目，按需调整后点击“安装所选修复”。"
        )
        self.refresh_button.set_sensitive(not self.busy)
        self._sync_select_all()
        self._update_selection()
        self._update_kernel_repair()
        return False

    def _preselect_pending(self):
        if self.busy or self.reading:
            return
        for ident, box in self.checkboxes.items():
            status = self.statuses.get(ident)
            active = bool(status and status["state"] == "action")
            if ident == "wifi-hotspot" and not self.wifi_names:
                # Without a connected upstream interface the hotspot repair
                # cannot run; keep it visible but do not block the first batch.
                active = False
            if ident == "kernel-dkms" and status and status["state"] == "reboot":
                box.set_sensitive(False)
                active = False
            elif not self.busy:
                box.set_sensitive(True)
            box.set_active(active)

    def refresh(self):
        if self.closed or self.busy or self.reading:
            return False
        if not self.update_checked_once and not self.update_checking and not self.update_running:
            self.check_updates()
        self.reading = True
        self.statuses = {}
        self.status_label.set_text("正在检查系统状态…")
        self.refresh_button.set_sensitive(False)
        self.install_button.set_sensitive(False)
        self._sync_select_all()
        self._update_kernel_repair()

        def work():
            try:
                statuses = collect_statuses()
                interfaces = detect_wireless_interfaces()
            except Exception as exc:
                GLib.idle_add(self._refresh_failed, str(exc))
                return
            GLib.idle_add(self._apply_interfaces, interfaces, statuses)

        threading.Thread(target=work, daemon=True).start()
        return False

    def _refresh_failed(self, detail):
        self.reading = False
        if not self.closed:
            self.status_label.set_text("检查失败：" + detail + "；请点击“重新检查”再操作。")
            self.refresh_button.set_sensitive(not self.busy)
            self._sync_select_all()
            self._update_selection()
        return False

    def _apply_interfaces(self, interfaces, statuses):
        self.wifi_names = interfaces
        labels = [name + ("（当前已连接）" if _is_connected(name) else "") for name in interfaces]
        self.wifi_dropdown.set_model(Gtk.StringList.new(labels or ["未检测到 Wi‑Fi 网卡"]))
        self.wifi_dropdown.set_selected(0 if interfaces else Gtk.INVALID_LIST_POSITION)
        self._apply_statuses(statuses)
        return False

    def selected(self):
        return [ident for ident, box in self.checkboxes.items() if box.get_active()]

    def selected_upstream(self):
        index = self.wifi_dropdown.get_selected()
        if index == Gtk.INVALID_LIST_POSITION or index >= len(self.wifi_names):
            return None
        return self.wifi_names[index]

    def _toggle_all(self):
        if self.busy or self.reading:
            return
        boxes = [box for box in self.checkboxes.values() if box.get_sensitive()]
        if not boxes:
            return
        target = not all(box.get_active() for box in self.checkboxes.values()
                         if box.get_sensitive())
        for box in boxes:
            box.set_active(target)
        self._sync_select_all()

    def _sync_select_all(self):
        selectable = [box for box in self.checkboxes.values() if box.get_sensitive()]
        all_selected = bool(selectable) and all(box.get_active() for box in selectable)
        self.select_all_button.set_label("取消全选" if all_selected else "全选")
        self.select_all_button.set_sensitive(not self.busy and not self.reading and bool(selectable))

    def _selection_changed(self):
        # During refresh, keep the action button disabled until the complete
        # state arrives so no stale result can enable an unsafe action.
        if self.reading:
            return
        self._sync_select_all()
        self._update_selection()

    def _update_selection(self):
        chosen = self.selected()
        self.wifi_box.set_visible("wifi-hotspot" in chosen)
        self.wifi_dropdown.set_sensitive(bool(self.wifi_names) and not self.busy and not self.reading)
        warning = []
        for ident in chosen:
            if ident in self.statuses and self.statuses[ident]["state"] in ("unavailable", "reboot"):
                warning.append(ITEM_BY_ID[ident]["title"])
        self.confirm.set_visible(bool(warning))
        self.confirm.set_text(("暂不可用，需先处理：" + "、".join(warning)) if warning else "")
        self.install_button.set_label(f"安装所选修复（{len(chosen)}）" if chosen else "安装所选修复")
        known = all(ident in self.statuses for ident in chosen)
        ready = (bool(chosen) and known and not self.busy and not self.reading
                 and not warning)
        self.install_button.set_sensitive(ready)
        if self.busy:
            tip = "正在执行，请等待完成"
        elif self.reading:
            tip = "正在检查系统状态，请稍候"
        elif not chosen:
            tip = "选择至少一项修复"
        elif warning:
            tip = "有暂不可用的项目，请先查看说明"
        elif not known:
            tip = "等待状态检查完成"
        else:
            tip = "先查看确认说明，再请求必要的系统授权"
        self.install_button.set_tooltip_text(tip)
        self._update_kernel_repair()

    def _kernel_repair_available(self):
        if self.busy or self.pending or self.reading or self.closed:
            return False
        status = self.statuses.get("kernel-dkms")
        if not status:
            return False
        return status["state"] in ("ok", "action")

    def _update_kernel_repair(self):
        button = getattr(self, "kernel_repair_button", None)
        if button is None:
            return
        available = self._kernel_repair_available()
        button.set_sensitive(available)
        status = self.statuses.get("kernel-dkms")
        if self.busy:
            tip = "正在执行，请等待完成"
        elif self.reading:
            tip = "正在检查系统状态，请稍候"
        elif status and status["state"] == "reboot":
            tip = "请先保存工作并重启进入新内核；当前旧内核缺少 headers，无法就地修复"
        elif status and status["state"] == "unavailable":
            tip = "暂不可用：" + (status.get("detail") or status["text"])
        else:
            tip = "只为当前正在运行的内核重新构建并安装驱动；不自动重启"
        button.set_tooltip_text(tip)

    def _set_busy(self, busy):
        self.busy = busy
        self.refresh_button.set_sensitive(not busy and not self.reading)
        self.update_check_button.set_sensitive(
            not busy and not self.reading and not self.update_checking and not self.update_running
        )
        kernel_status = self.statuses.get("kernel-dkms")
        pending_reboot = bool(kernel_status and kernel_status["state"] == "reboot")
        for ident, box in self.checkboxes.items():
            box.set_sensitive(not busy and not (ident == "kernel-dkms" and pending_reboot))
        self._sync_select_all()
        self._update_selection()

    def _request_kernel_repair(self):
        if self.busy or self.pending or self.reading or self.closed or self.update_running:
            return
        if not self._kernel_repair_available():
            return
        self._close_result()
        self.confirm_dialog = Gtk.Window(transient_for=self.get_root(), modal=True, title="修复内核驱动")
        self.confirm_dialog.set_default_size(600, 300)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        content.add_css_class("page-root")
        self.confirm_dialog.set_child(content)
        kernel = self.statuses.get("kernel-dkms", {}).get("detail", "")
        heading = Gtk.Label(label="只为当前正在运行的内核重新构建并安装 MRID6 驱动。", xalign=0, wrap=True)
        content.append(heading)
        detail = (
            (kernel + "\n\n" if kernel else "")
            + "当前内核缺少 headers 或 DKMS 时会尝试从软件源安装（需要联网）；会请求一次系统授权。"
            + "\n不会卸载正在使用的驱动，也不会自动重启电脑；新模块在下次启动当前内核时生效。"
        )
        note = Gtk.Label(label=detail, xalign=0, yalign=0, wrap=True)
        content.append(note)
        buttons = Gtk.Box(spacing=10)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: self._close_confirm())
        go = Gtk.Button(label="确认并修复")
        go.add_css_class("suggested-action")
        go.connect("clicked", lambda _b: self._confirm_kernel_repair())
        buttons.append(cancel)
        buttons.append(go)
        content.append(buttons)
        self.confirm_dialog.connect("close-request", lambda *_a: self._close_confirm() or True)
        self.confirm_dialog.present()

    def _confirm_kernel_repair(self):
        self._close_confirm()
        self._start(["kernel-dkms"], None)

    def _request_run(self):
        if self.busy or self.pending or self.reading or self.closed or self.update_running:
            return
        chosen = self.selected()
        if not chosen:
            self._set_message("请先选择要安装或修复的项目。", warning=True)
            return
        upstream = self.selected_upstream() if "wifi-hotspot" in chosen else None
        if "wifi-hotspot" in chosen and not upstream:
            self._set_message("未检测到可用的上游 Wi‑Fi 网卡；请先连接 Wi‑Fi 并重新检查。", warning=True)
            return
        try:
            validate_selection(chosen, upstream)
        except (ValueError, RuntimeError) as exc:
            self._set_message(str(exc), warning=True)
            return
        self._close_result()
        self.confirm_dialog = Gtk.Window(transient_for=self.get_root(), modal=True, title="确认安装与修复")
        self.confirm_dialog.set_default_size(620, 400)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        content.add_css_class("page-root")
        self.confirm_dialog.set_child(content)
        detail = "、".join(ITEM_BY_ID[ident]["title"] for ident in chosen)
        heading = Gtk.Label(label=f"已选 {len(chosen)} 项：{detail}。", xalign=0, wrap=True)
        content.append(heading)
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        explanation = Gtk.Label(label=describe_selection(chosen, upstream), xalign=0, yalign=0, wrap=True)
        scroller.set_child(explanation)
        content.append(scroller)
        buttons = Gtk.Box(spacing=10)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: self._close_confirm())
        go = Gtk.Button(label="确认并继续")
        go.add_css_class("suggested-action")
        go.connect("clicked", lambda _b, c=chosen, u=upstream: self._confirm_go(c, u))
        buttons.append(cancel)
        buttons.append(go)
        content.append(buttons)
        self.confirm_dialog.connect("close-request", lambda *_a: self._close_confirm() or True)
        self.confirm_dialog.present()

    def _confirm_go(self, chosen, upstream):
        self._close_confirm()
        self._start(chosen, upstream)

    def _close_confirm(self):
        dialog, self.confirm_dialog = self.confirm_dialog, None
        if dialog is not None:
            dialog.destroy()

    def _close_result(self):
        dialog, self.result_dialog = self.result_dialog, None
        if dialog is not None:
            dialog.destroy()

    def _start(self, chosen, upstream):
        if self.busy or self.pending or self.closed or self.update_running:
            return
        self.pending = True
        self._set_busy(True)
        self._set_message("正在准备修复…")
        self.status_label.set_text("正在执行所选修复，请稍候…")

        def work():
            def progress(text):
                GLib.idle_add(self._progress_from_thread, text)
            try:
                ok, output = run_repairs(chosen, upstream, progress=progress)
                error = None
            except Exception as exc:
                ok, output, error = False, str(exc), str(exc)
            GLib.idle_add(self._clear_pending, ok, output, error)

        threading.Thread(target=work, daemon=True).start()

    def _clear_pending(self, ok, output, error):
        self.pending = False
        self._complete(ok, output, error)
        return False

    def _progress_from_thread(self, text):
        if self.closed:
            return False
        self._set_message(text)
        self.status_label.set_text(text)
        return False

    def _complete(self, ok, output, error):
        self.busy = False
        if self.closed:
            return False
        text = output or error or ("修复操作已完成，请查看刷新后的状态。" if ok else "修复未完成，请重试。")
        self._set_message(text, warning=not ok)
        self.status_label.set_text("已执行操作；请查看下方结果和刷新后的状态。")
        if self.window_is_visible():
            self._show_result(text, not ok)
        self._set_busy(False)
        self.refresh()
        return False

    def window_is_visible(self):
        root = self.get_root()
        return root is not None and bool(root.get_visible())

    def _show_result(self, text, warning):
        self._close_result()
        self.result_dialog = Gtk.Window(transient_for=self.get_root(), modal=True, title="修复结果")
        self.result_dialog.set_default_size(660, 420)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.add_css_class("page-root")
        self.result_dialog.set_child(content)
        heading = Gtk.Label(label="操作未全部完成" if warning else "操作结果", xalign=0)
        heading.add_css_class("card-title")
        content.append(heading)
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        body = Gtk.Label(label=text, xalign=0, yalign=0, wrap=True, selectable=True)
        body.set_focusable(True)
        scroller.set_child(body)
        content.append(scroller)
        close = Gtk.Button(label="关闭结果")
        close.set_halign(Gtk.Align.END)
        close.connect("clicked", lambda _b: self._close_result())
        content.append(close)
        self.result_dialog.connect("close-request", lambda *_a: self._close_result() or True)
        self.result_dialog.present()

    def shutdown(self):
        self.closed = True
        self._close_confirm()
        self._close_result()


def _is_connected(interface):
    from system_maintenance import _run
    try:
        result = _run(["/usr/bin/nmcli", "-t", "-g", "GENERAL.STATE", "device", "show", interface], timeout=3)
        return result.returncode == 0 and result.stdout.strip().startswith("100")
    except OSError:
        return False
