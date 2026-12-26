"""System repair catalog, read-only status probes and install commands.

Privileged work is restricted to the root-owned dispatcher installed with the
application. The UI never runs arbitrary commands or passes paths to root.
"""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from types import SimpleNamespace

from app_updater import APP_VERSION, check_for_update

MODULE_DIR = Path("/usr/lib/mrid6-module")
ROOT_ADMIN = MODULE_DIR / "mrid6-module-maintenance.py"
ROOT_TOOLS = MODULE_DIR / "mrid6-module-tools"
HELPER = MODULE_DIR / "mrid6-gpu-mode-helper.py"
PKEXEC = "/usr/bin/pkexec"
APP_DIR = Path(__file__).resolve().parent
TOOLS_DIR = APP_DIR / "tools" if (APP_DIR / "tools").is_dir() else APP_DIR
POWER_INSTALLER = TOOLS_DIR / "install-power-profile-sync.sh"
MODULES_ROOT = Path("/usr/lib/modules")
LOCAL_MODULE_DIR = Path.home() / ".local" / "lib" / "mrid6-module"
USER_UNIT_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd" / "user"
LOCAL_STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "mrid6-module"
SYSTEM_POWER_SCRIPT = Path("/usr/lib/mrid6-module/power-profile-sync.py")
SYSTEM_POWER_UNIT = Path("/usr/lib/systemd/user/mrid6-power-profile-sync.service")
RESOLV_CONF = Path("/etc/resolv.conf")
DNS_STUB = Path("/run/systemd/resolve/stub-resolv.conf")
RESOLVED_CONF = Path("/etc/NetworkManager/conf.d/90-mrid6-resolved.conf")
WIFI_CONFIG = Path("/etc/mrid6-module/wifi-share.json")
WIFI_DISPATCHER = Path("/etc/NetworkManager/dispatcher.d/90-wifi-share")
WIFI_PRE_DOWN = Path("/etc/NetworkManager/dispatcher.d/pre-down.d/90-wifi-share")
WIFI_SERVICE_UNIT = Path("/etc/systemd/system/wifi-share-interface.service")
WIFI_INTERFACE_SCRIPT = MODULE_DIR / "mrid6-module-tools" / "network" / "wifi-share-interface"
WIFI_PROFILE_UUID = "5012d988-a027-49ea-b467-fd51262b5d7a"
POWER_PROFILES_SERVICE = "power-profiles-daemon.service"

ROOT_FILES = {
    "gpu-mode-helper.py": True,
    "install-kernel-dkms.py": True,
    "update-application.py": True,
    "bitland-mifs-wmi.c": False,
    "Makefile": False,
    "dkms.conf.in": False,
    "repair-upower.py": True,
    "fix-resolved-dns.py": True,
    "restore-network.py": True,
    "network/90-wifi-share": True,
    "network/wifi-share-interface": True,
    "network/wifi-share-interface.service": False,
}
HOTSPOT_TOOLS = ("iw", "nmcli", "dnsmasq", "nft", "ufw")

ITEMS = (
    {
        "id": "power-profile",
        "title": "电源档同步服务",
        "description": "让 KDE 显示的电源档跟随 MRID6 固件；使用用户级后台服务，不额外索取管理员密码。需要 Power Profiles 服务正常运行。",
        "admin": False,
    },
    {
        "id": "helper",
        "title": "显卡与键盘授权组件",
        "description": "从随软件包安装的 root 库重新安装显卡模式与键盘灯的授权辅助程序。只替换程序文件，不修改当前显卡模式、固定颜色、亮度或正在运行的灯效。",
        "admin": True,
    },
    {
        "id": "kernel-dkms",
        "title": "内核驱动（DKMS）",
        "description": "只为当前正在运行的内核构建和安装 MRID6 驱动；缺少 headers 或 DKMS 时会尝试从软件源安装（需要联网）。内核升级后如果页面提示“需要重启进入新内核”，请先重启进入新内核，不要修复旧内核；重启后若驱动仍未自动重建，再点击右侧“修复内核驱动”。不会卸载当前驱动或自动重启，新模块在下次启动当前内核时生效。",
        "admin": True,
    },
    {
        "id": "upower",
        "title": "UPower 电源服务",
        "description": "结束手动调试的 upowerd，交回系统正式服务管理，保留软件包的安全限制和自动重启。",
        "admin": True,
    },
    {
        "id": "dns",
        "title": "DNS（NetworkManager + systemd-resolved）",
        "description": "修正 resolv.conf 指向和 NetworkManager 配置；先备份，失败时回退。只重载配置，不重启网络、Wi‑Fi 或热点。",
        "admin": True,
    },
    {
        "id": "wifi-hotspot",
        "title": "Wi‑Fi 热点恢复（WiFi-Share）",
        "description": "恢复 WiFi-Share 备用配置、接口重建和信道同步。本软件包已内建 KDE 通用“热点”按钮修复：连接上游 Wi‑Fi 后直接点击网络菜单“热点”即可在 ap0 跟随上游信道启动，不断开 wlan0；系统 plasma-nm 升级到其他版本时会自动改用系统库，不影响 Plasma 启动。WiFi-Share 仍可手动连接；若上游现由 ap0 的普通配置承载，恢复会把上游切回 wlan0 并关闭 ap0 的自动连接（期间可能短暂切换网络）；不会自动打开热点。",
        "admin": True,
    },
)
ITEM_BY_ID = {item["id"]: item for item in ITEMS}
ADMIN_IDS = {item["id"] for item in ITEMS if item["admin"]}
UPSTREAM_RE = re.compile(r"^[A-Za-z0-9_-]{1,15}$")
DEFAULT_UPSTREAM = "wlan0"
MAX_OUTPUT_CHARS = 14000


def _run(args, *, timeout=5, env=None):
    try:
        return subprocess.run(
            args, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            errors="replace", timeout=timeout, check=False,
            env=env if env is None else dict(env),
        )
    except subprocess.TimeoutExpired as exc:
        return SimpleNamespace(returncode=124, stdout=exc.stdout or "", stderr="操作超时")
    except (OSError, subprocess.SubprocessError) as exc:
        return SimpleNamespace(returncode=127, stdout="", stderr=str(exc))


def _state(state, text, detail=""):
    return {"state": state, "text": text, "detail": detail}


def _is_root_executable(path):
    try:
        info = path.lstat()
    except OSError:
        return False
    return (stat.S_ISREG(info.st_mode) and info.st_uid == 0
            and not info.st_mode & 0o022 and bool(info.st_mode & stat.S_IXUSR))


def _is_root_dir(path):
    try:
        info = path.lstat()
    except OSError:
        return False
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == 0
            and not info.st_mode & 0o022)


def root_toolkit_ready():
    """Check the root-owned copy; never trust user-writable files as root tools."""
    if (not _is_root_dir(MODULE_DIR) or not _is_root_dir(ROOT_TOOLS)
            or not _is_root_dir(ROOT_TOOLS / "network")):
        return False
    if not _is_root_executable(ROOT_ADMIN):
        return False
    for relative, executable in ROOT_FILES.items():
        path = ROOT_TOOLS / relative
        try:
            info = path.lstat()
        except OSError:
            return False
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022
                or bool(info.st_mode & stat.S_IXUSR) != executable):
            return False
    return True


def probe_power():
    system_installed = SYSTEM_POWER_SCRIPT.is_file() and SYSTEM_POWER_UNIT.is_file()
    if not system_installed:
        scripts = [POWER_INSTALLER, TOOLS_DIR / "power-profile-sync.py",
                   TOOLS_DIR / "mrid6-power-profile-sync.service"]
        if not all(path.is_file() for path in scripts):
            return _state(
                "unavailable", "缺少内置安装器",
                "请重新安装“驯龙高手”软件包，或重新运行安装脚本更新应用目录。",
            )
    ppd = _run(["/usr/bin/systemctl", "is-active", POWER_PROFILES_SERVICE])
    if ppd.stdout.strip() not in ("active", "activating"):
        return _state(
            "unavailable", "Power Profiles 服务未运行",
            "请先启用 Power Profiles（power-profiles-daemon）；没有它时同步服务无法写入桌面电源档。"
            "若安装后未启用：sudo systemctl enable --now power-profiles-daemon.service",
        )
    local_unit = USER_UNIT_DIR / "mrid6-power-profile-sync.service"
    local_installed = ((LOCAL_MODULE_DIR / "power-profile-sync.py").is_file()
                       and local_unit.is_file())
    wants_link = USER_UNIT_DIR / "default.target.wants" / "mrid6-power-profile-sync.service"
    stale_link = wants_link.is_symlink() and not wants_link.exists()
    if system_installed and (local_unit.exists() or local_unit.is_symlink() or stale_link):
        detail = "检测到用户目录中的旧版服务（或失效自启链接）；选择此项并点击“安装所选修复”即可迁移。"
        return _state("action", "需要迁移旧版同步服务", detail)
    if not system_installed and not local_installed:
        return _state("action", "尚未安装")
    active = _run(["/usr/bin/systemctl", "--user", "is-active", "mrid6-power-profile-sync.service"])
    enabled = _run(["/usr/bin/systemctl", "--user", "is-enabled", "mrid6-power-profile-sync.service"])
    if active.stdout.strip() == "active" and enabled.stdout.strip() == "enabled":
        return _state("ok", "已安装并运行")
    if active.stdout.strip() == "active":
        return _state("action", "正在运行，但未设开机启动")
    return _state("action", "已安装，但未运行")


def running_kernel():
    """Return the release of the kernel this desktop session is actually running."""
    return os.uname().release


def kernel_dkms_state(kernel, status_text):
    """Return (installed, notes) for one kernel from ``dkms status`` output."""
    for line in status_text.splitlines():
        fields = [field.strip() for field in line.split(",")]
        if len(fields) < 3 or not fields[0].startswith("mrid6-bitland/"):
            continue
        # Format: package/version, kernel, arch: installed (extra notes)
        arch, _, detail = fields[-1].partition(":")
        if fields[1] != kernel or not detail.strip().startswith("installed"):
            continue
        notes = detail.strip()[len("installed"):].strip()
        return True, notes.strip("() ")
    return False, ""


def kernel_headers_package(kernel, modules_root=None):
    """Best-effort package name that provides headers for the running kernel."""
    root = MODULES_ROOT if modules_root is None else modules_root
    try:
        pkgbase = (root / kernel / "pkgbase").read_text(encoding="utf-8").strip()
        if pkgbase and all(c.isalnum() or c in "-_." for c in pkgbase):
            return pkgbase + "-headers"
    except OSError:
        pass
    if kernel.endswith("-cachyos-lts"):
        return "linux-cachyos-lts-headers"
    if kernel.endswith("-cachyos"):
        return "linux-cachyos-headers"
    if kernel.endswith("-arch"):
        return "linux-headers"
    return None


def kernel_version_key(kernel):
    """Return numeric version components for ordering kernel releases."""
    return tuple(int(part) for part in re.findall(r"\d+", kernel))


def newer_kernels_with_headers(kernel, modules_root=None):
    """Installed newer kernels of the same flavor that already have headers."""
    root = MODULES_ROOT if modules_root is None else modules_root
    running_package = kernel_headers_package(kernel, root)
    running_key = kernel_version_key(kernel)
    if not running_package or not running_key:
        return []
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    results = []
    for entry in entries:
        if entry.name == kernel or not entry.is_dir():
            continue
        if not (entry / "build" / "Makefile").is_file():
            continue
        if kernel_headers_package(entry.name, root) != running_package:
            continue
        candidate_key = kernel_version_key(entry.name)
        if candidate_key and candidate_key > running_key:
            results.append((candidate_key, entry.name))
    return [name for _key, name in sorted(results)]


def _dkms_note_text(notes):
    """Explain harmless DKMS notes instead of exposing the raw English note."""
    remaining = notes
    parts = []
    if "Original modules exist" in remaining:
        parts.append("已替换系统原有同名模块，正常且不影响使用")
        remaining = remaining.replace("Original modules exist", "").strip(" ()")
    if remaining:
        parts.append("DKMS 备注：" + remaining)
    return "；".join(parts)


def probe_kernel():
    """Report readiness for the running kernel, or a pending reboot after upgrades."""
    kernel = running_kernel()
    build = MODULES_ROOT / kernel / "build" / "Makefile"
    if not build.is_file():
        newer = newer_kernels_with_headers(kernel)
        if newer:
            target = newer[-1]
            dkms_available = shutil.which("dkms", path="/usr/bin:/usr/sbin")
            installed, _notes = False, ""
            if dkms_available:
                result = _run(["/usr/bin/dkms", "status", "-m", "mrid6-bitland"], timeout=8)
                installed, _notes = kernel_dkms_state(target, result.stdout)
            if installed:
                detail = (
                    f"当前运行内核 {kernel} 的 headers 已被内核升级替换，无法为它补装或修复；"
                    f"较新的内核 {target} 的 headers 与 DKMS 驱动均已就绪。"
                    f"请保存工作并重启进入 {target}，重启后无需再次修复。"
                )
            else:
                detail = (
                    f"当前运行内核 {kernel} 的 headers 已被内核升级替换，无法为它补装；"
                    f"较新的内核 {target} 的 headers 已安装。请先保存工作并重启进入 {target}，"
                    "重启后如果驱动尚未就绪，再点击“修复内核驱动”。"
                )
            return _state("reboot", "需要重启进入新内核", detail)
        package = kernel_headers_package(kernel)
        hint = ("（" + package + "）") if package else ""
        return _state(
            "action", "当前内核缺少 headers",
            f"当前运行内核 {kernel} 没有匹配的 headers{hint}；点击“修复内核驱动”会尝试从软件源安装匹配的 headers 并构建驱动（需要联网）。",
        )
    if not shutil.which("dkms", path="/usr/bin:/usr/sbin"):
        return _state("action", "需要安装 DKMS", f"将为当前内核 {kernel} 安装 DKMS 并构建驱动。")
    result = _run(["/usr/bin/dkms", "status", "-m", "mrid6-bitland"], timeout=8)
    installed, notes = kernel_dkms_state(kernel, result.stdout)
    if installed:
        detail = f"当前运行内核：{kernel}"
        explained = _dkms_note_text(notes)
        if explained:
            detail += f"（{explained}）"
        return _state("ok", "当前内核已安装", detail)
    return _state(
        "action", "当前内核需要修复",
        f"当前运行内核 {kernel} 尚未安装 DKMS 驱动。升级内核后若自动重建未成功，点击“修复内核驱动”重试。",
    )


def probe_helper():
    source = ROOT_TOOLS / "gpu-mode-helper.py"
    if not _is_root_executable(source):
        return _state("unavailable", "缺少内置授权组件", "请重新安装“驯龙高手”软件包，或重新运行安装脚本。")
    if not _is_root_executable(HELPER):
        return _state("action", "授权辅助程序缺失或权限异常")
    try:
        same = HELPER.read_bytes() == source.read_bytes()
    except OSError as exc:
        return _state("action", "无法核对授权辅助程序", str(exc))
    if not same:
        return _state("action", "授权辅助程序版本不一致")
    return _state("ok", "已就绪")


def probe_upower():
    active = _run(["/usr/bin/systemctl", "is-active", "upower.service"])
    if active.stdout.strip() != "active":
        return _state("action", "UPower 正式服务未运行")
    service = _run(["/usr/bin/systemctl", "show", "upower.service", "-p", "MainPID", "--value"])
    try:
        service_pid = int(service.stdout.strip())
    except ValueError:
        service_pid = 0
    owner = _run([
        "/usr/bin/busctl", "--system", "call", "org.freedesktop.DBus",
        "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetConnectionUnixProcessID",
        "s", "org.freedesktop.UPower",
    ])
    match = re.search(r"u\s+(\d+)\s*$", owner.stdout.strip())
    owner_pid = int(match.group(1)) if match else 0
    if service_pid > 0 and owner_pid == service_pid:
        return _state("ok", "正式服务运行中")
    return _state("action", "UPower 总线连接异常")


def probe_dns():
    try:
        stub_exists = DNS_STUB.is_file()
        resolv_ok = RESOLV_CONF.is_symlink() and RESOLV_CONF.resolve() == DNS_STUB.resolve()
        config_ok = False
        if RESOLVED_CONF.is_file():
            values = {line.strip() for line in RESOLVED_CONF.read_text(encoding="utf-8").splitlines()
                      if line.strip() and not line.lstrip().startswith("#")}
            config_ok = {"dns=systemd-resolved", "rc-manager=symlink"} <= values
    except OSError as exc:
        return _state("unavailable", "无法读取 DNS 配置", str(exc))
    if not stub_exists:
        return _state("unavailable", "systemd-resolved 未启用", "缺少 stub 解析文件，无法修复。")
    resolved = _run(["/usr/bin/systemctl", "is-active", "systemd-resolved.service"]).stdout.strip()
    network = _run(["/usr/bin/systemctl", "is-active", "NetworkManager.service"]).stdout.strip()
    if resolved != "active" or network != "active":
        return _state("unavailable", "网络服务未正常运行", "需先启用 NetworkManager 和 systemd-resolved。")
    if resolv_ok and config_ok:
        return _state("ok", "配置正确")
    missing = []
    if not resolv_ok:
        missing.append("resolv.conf 指向")
    if not config_ok:
        missing.append("NetworkManager 配置")
    return _state("action", "需要修复", "、".join(missing))


def hotspot_profile_issue(active_uuid, profiles_output):
    """Return actionable diagnostics for connections occupying the AP iface."""
    profiles = {}
    for line in profiles_output.splitlines():
        fields = line.split(":")
        if len(fields) == 4:
            profiles[fields[0]] = fields[1:]
    if active_uuid and active_uuid != WIFI_PROFILE_UUID:
        active_profile = profiles.get(active_uuid)
        if active_profile and active_profile[0] == "ap0" and active_profile[1] == "ap":
            return _state("ok", "其他热点正在 ap0 运行", "当前 ap0 正在运行 KDE 创建的热点；它未必会在上游 Wi‑Fi 信道改变后自动同步。")
        return _state(
            "action", "ap0 正被其他连接占用",
            "热点应由 ap0 提供、由 wlan0 连接上游。恢复会尝试先把上游切回 wlan0（可能短暂断网），再关闭 ap0 上普通 Wi‑Fi 配置的自动连接；随后可在 KDE 网络菜单点击“热点”（修复已随本软件包安装）或连接 WiFi-Share。",
        )
    for uuid, fields in profiles.items():
        if (uuid != WIFI_PROFILE_UUID and fields[0] == "ap0"
                and fields[1] != "ap" and fields[2].lower() in ("yes", "是")):
            return _state(
                "action", "ap0 有普通 Wi‑Fi 自动连接配置",
                "这可能让 ap0 与 wlan0 同时连接路由器，导致热点无法启动。执行热点恢复可关闭该配置的自动连接，不影响 wlan0 上网。",
            )
    return None


def probe_hotspot():
    missing = [tool for tool in HOTSPOT_TOOLS if not shutil.which(tool, path="/usr/bin:/usr/sbin")]
    if missing:
        return _state(
            "unavailable", "缺少热点依赖",
            "缺少系统工具：" + "、".join(missing) + "；请先用系统包管理器安装，再回来重新检查。",
        )
    partial = _state(
        "action", "热点配置尚未恢复",
        "在“上游 Wi‑Fi 网卡”中选择已连接 Wi‑Fi 的接口；恢复不会自动打开热点或重启网络。",
    )
    try:
        link_ok = WIFI_PRE_DOWN.is_symlink() and os.readlink(WIFI_PRE_DOWN) == "../90-wifi-share"
    except OSError:
        link_ok = False
    service_matches = False
    try:
        service_matches = f"ExecStart={WIFI_INTERFACE_SCRIPT}" in WIFI_SERVICE_UNIT.read_text(
            encoding="utf-8").splitlines()
    except OSError:
        pass
    installed = (
        WIFI_CONFIG.is_file() and WIFI_DISPATCHER.is_file() and link_ok
        and WIFI_SERVICE_UNIT.is_file() and service_matches
        and WIFI_INTERFACE_SCRIPT.is_file()
    )
    if not installed:
        return partial
    enabled = _run(["/usr/bin/systemctl", "is-enabled", "wifi-share-interface.service"])
    if enabled.stdout.strip() != "enabled":
        return _state("action", "已安装，但接口服务未设开机启用")

    # Detect the live interface role separately from the installed repair
    # components. A saved profile bound to ap0 must not turn that AP-only
    # interface into a second upstream station connection.
    active = _run(["/usr/bin/nmcli", "-g", "GENERAL.CON-UUID", "device", "show", "ap0"])
    active_uuid = active.stdout.strip() if active.returncode == 0 else ""
    profiles = []
    uuids = _run(["/usr/bin/nmcli", "-g", "UUID", "connection", "show"])
    if uuids.returncode == 0:
        for uuid in uuids.stdout.splitlines():
            details = _run([
                "/usr/bin/nmcli", "-g", "connection.interface-name,802-11-wireless.mode,connection.autoconnect",
                "connection", "show", "uuid", uuid,
            ])
            fields = details.stdout.splitlines()
            if details.returncode == 0 and len(fields) == 3:
                profiles.append(":".join([uuid, *fields]))
    issue = hotspot_profile_issue(active_uuid, "\n".join(profiles))
    if issue:
        return issue
    if active_uuid == WIFI_PROFILE_UUID:
        return _state("ok", "热点正在运行", "当前由 ap0 提供 WiFi-Share；关闭时请在 KDE 网络菜单断开该连接。")
    if enabled.stdout.strip() == "enabled":
        return _state("ok", "已配置（热点需手动启动）", "先连接上游 Wi‑Fi。点击 KDE 网络菜单的通用“热点”按钮会在 ap0 跟随上游信道启动（修复已随本软件包安装）；也可手动连接 WiFi-Share。")
    return _state("action", "已安装，但接口服务未设开机启用")


def detect_wireless_interfaces():
    result = _run(["/usr/bin/nmcli", "-t", "-f", "DEVICE,TYPE", "device", "status"], timeout=4)
    names = []
    if result.returncode == 0:
        for line in result.stdout.splitlines():
            fields = line.split(":")
            if len(fields) >= 2 and fields[1] == "wifi":
                device = fields[0]
                if device != "ap0" and not device.startswith("p2p"):
                    names.append(device)
    return sorted(set(names))


def collect_statuses():
    statuses = {}
    admin_ready = root_toolkit_ready()
    for item in ITEMS:
        ident = item["id"]
        if item["admin"] and not admin_ready:
            statuses[ident] = _state(
                "unavailable", "缺少随应用安装的修复组件",
                "请重新安装“驯龙高手”软件包（或重新运行安装脚本），再打开本页面。",
            )
            continue
        if ident == "power-profile":
            statuses[ident] = probe_power()
        elif ident == "helper":
            statuses[ident] = probe_helper()
        elif ident == "kernel-dkms":
            statuses[ident] = probe_kernel()
        elif ident == "upower":
            statuses[ident] = probe_upower()
        elif ident == "dns":
            statuses[ident] = probe_dns()
        elif ident == "wifi-hotspot":
            statuses[ident] = probe_hotspot()
    return statuses


def validate_selection(selected, upstream=None):
    chosen = list(dict.fromkeys(selected))
    for ident in chosen:
        if ident not in ITEM_BY_ID:
            raise ValueError("包含未知修复项。")
    if "wifi-hotspot" in chosen:
        if not UPSTREAM_RE.fullmatch(upstream or ""):
            raise ValueError("请先选择有效的上游 Wi-Fi 网卡。")
    admin_chosen = [ident for ident in chosen if ident in ADMIN_IDS]
    if admin_chosen and not root_toolkit_ready():
        raise RuntimeError("缺少随应用安装的系统修复组件，请重新安装“驯龙高手”软件包。")
    return chosen


def build_root_command(selected, upstream=None):
    admin_chosen = [ident for ident in selected if ident in ADMIN_IDS]
    if not admin_chosen:
        return None
    command = [
        PKEXEC, "/usr/bin/python3", "-I", str(ROOT_ADMIN),
        "--actions", ",".join(admin_chosen),
    ]
    if "wifi-hotspot" in admin_chosen:
        command.extend(["--upstream", upstream])
    return command


def build_update_command():
    """Fixed root action for installing the latest 驯龙高手 package."""
    if not root_toolkit_ready():
        raise RuntimeError("缺少随应用安装的系统修复组件，请重新安装“驯龙高手”软件包。")
    return [
        PKEXEC, "/usr/bin/python3", "-I", str(ROOT_ADMIN),
        "--actions", "app-update",
    ]


def run_app_update(*, progress=None):
    """Download, verify and install the newer package through the root dispatcher."""
    command = build_update_command()
    if progress:
        progress("正在下载并校验更新；需要时请在授权窗口中输入密码…")
    result = _run(command, timeout=1800)
    text = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
    if result.returncode != 0:
        if result.returncode == 124:
            message = "未完成：操作超时。"
        elif result.returncode < 0:
            message = "未完成：系统授权被取消，或操作被中断。"
        elif result.returncode in (126, 127) and not result.stdout.strip():
            message = "未完成：系统授权已取消，或没有可用的授权代理。"
        else:
            message = "应用更新未完成。"
        text = "\n".join(part for part in (text, message) if part)
        return False, _clip(text)
    return True, _clip(text or "应用更新完成。请重新打开“驯龙高手”，并按提示注销重新登录或重启 Plasma。")


def _clip(text):
    text = text.strip()
    if len(text) > MAX_OUTPUT_CHARS:
        return text[:MAX_OUTPUT_CHARS] + "\n…（输出过长，已截断）"
    return text


def run_repairs(selected, upstream=None, *, progress=None):
    """Run one user-level installer and/or one root batch if needed.

    Returns (ok, output). No shell or user-provided path is passed to root.
    """
    chosen = validate_selection(selected, upstream)
    if not chosen:
        raise ValueError("请先选择要安装或修复的项目。")
    output = []
    failed = []
    if "power-profile" in chosen:
        user_env = dict(os.environ, PATH="/usr/bin:/usr/sbin")
        if "XDG_RUNTIME_DIR" not in user_env:
            user_env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
        if "DBUS_SESSION_BUS_ADDRESS" not in user_env:
            user_env["DBUS_SESSION_BUS_ADDRESS"] = (
                "unix:path=" + user_env["XDG_RUNTIME_DIR"] + "/bus")
        env = user_env
        try:
            if SYSTEM_POWER_SCRIPT.is_file() and SYSTEM_POWER_UNIT.is_file():
                local_unit = USER_UNIT_DIR / "mrid6-power-profile-sync.service"
                wants_link = USER_UNIT_DIR / "default.target.wants" / "mrid6-power-profile-sync.service"
                stale_link = wants_link.is_symlink() and not wants_link.exists()
                if local_unit.exists() or local_unit.is_symlink():
                    if progress:
                        progress("正在迁移旧的用户级电源档同步服务…")
                    _run(["/usr/bin/systemctl", "--user", "disable", "--now",
                          "mrid6-power-profile-sync.service"], timeout=30, env=env)
                    backup = LOCAL_STATE_DIR / (
                        "power-sync-migrate-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
                    backup.mkdir(parents=True, mode=0o700)
                    for path in (local_unit, LOCAL_MODULE_DIR / "power-profile-sync.py"):
                        if path.exists() or path.is_symlink():
                            if path.is_file() or path.is_symlink():
                                shutil.copy2(path, backup / path.name, follow_symlinks=False)
                                path.unlink()
                    output.append(f"【旧版同步服务迁移】\n已备份到：{backup}")
                if stale_link:
                    try:
                        wants_link.unlink()
                    except OSError:
                        pass
                if progress:
                    progress("正在启用随软件包安装的电源档同步服务…")
                _run(["/usr/bin/systemctl", "--user", "daemon-reload"], timeout=30, env=env)
                # Restart even when the unit was already active so a process
                # left over from the old ~/.local copy is replaced by the
                # packaged service now.
                enabled_result = _run(["/usr/bin/systemctl", "--user", "enable",
                                       "mrid6-power-profile-sync.service"], timeout=30, env=env)
                if enabled_result.returncode != 0:
                    result = enabled_result
                else:
                    result = _run(["/usr/bin/systemctl", "--user", "restart",
                                   "mrid6-power-profile-sync.service"], timeout=60, env=env)
            else:
                if progress:
                    progress("正在安装电源档同步服务…")
                result = _run(["/usr/bin/bash", str(POWER_INSTALLER)], timeout=120, env=env)
        except OSError as exc:
            result = SimpleNamespace(returncode=127, stdout="", stderr=str(exc))
        text = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
        output.append("【电源档同步服务】\n" + (text or f"返回状态 {result.returncode}"))
        if result.returncode != 0:
            failed.append("电源档同步服务")
    if any(ident in ADMIN_IDS for ident in chosen):
        if progress:
            progress("正在执行系统修复，需要时请在授权窗口中输入密码…")
        result = _run(build_root_command(chosen, upstream), timeout=1800)
        text = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
        output.append("【系统修复】\n" + (text or f"返回状态 {result.returncode}"))
        if result.returncode != 0:
            if result.returncode == 124:
                output.append("未完成：操作超时。")
            elif result.returncode < 0:
                output.append("未完成：系统授权被取消，或操作被中断。")
            elif result.returncode in (126, 127) and not result.stdout.strip():
                output.append("未完成：系统授权已取消，或没有可用的授权代理。")
            failed.append("系统修复")
    message = _clip("\n\n".join(output))
    return not failed, message


def describe_selection(selected, upstream=None):
    names = [ITEM_BY_ID[ident]["title"] for ident in selected if ident in ITEM_BY_ID]
    detail = "将执行：\n" + "\n".join("• " + name for name in names)
    if "wifi-hotspot" in selected:
        detail += f"\n\n上游 Wi-Fi 网卡：{upstream}"
        detail += (
            "\n如果当前上网的普通 Wi‑Fi 被错误绑定在 ap0 上，恢复会先把同一 Wi‑Fi 切回 "
            "wlan0（已有同名配置时），再关闭 ap0 上的普通自动连接；切换期间可能短暂断网。"
            "如果找不到同名 wlan0 配置，脚本会停止并保留当前连接，不会静默断网或修改其他网络。"
        )
    if "kernel-dkms" in selected:
        detail += (
            "\n\n内核驱动只会为当前运行的内核构建；缺少 headers 或 DKMS 时尝试从软件源安装（需要联网）。"
            "如果内核刚升级而尚未重启，无法为旧内核补装 headers，脚本会提示先重启进入新内核。"
        )
    detail += (
        "\n\n需要管理员权限的项目会请求系统授权，并共享同一次授权执行。"
        "\n修复不会自动重启电脑；内核驱动只为当前运行内核构建，新模块在下次启动当前内核时生效。"
        "\nWi‑Fi 热点恢复不会自动打开热点；如果新建热点配置，新密码只在结果中显示一次。"
        "\n授权辅助程序更新后，新启动的驯龙高手会使用新版本；当前进程仍使用已授权的旧版本。"
    )
    return detail
