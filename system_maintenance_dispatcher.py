#!/usr/bin/python3 -I
"""Root-only, allow-listed dispatcher for the asset installed with 驯龙高手.

No command, executable path or username is accepted from the caller. The UI
only chooses known repair IDs; the desktop account comes from pkexec itself.
"""

from __future__ import annotations

from datetime import datetime
import argparse
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import sys

MODULE_DIR = Path("/usr/lib/mrid6-module")
TOOLS = MODULE_DIR / "mrid6-module-tools"
HELPER = MODULE_DIR / "mrid6-gpu-mode-helper.py"
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
DEVICE_RE = re.compile(r"^[A-Za-z0-9_-]{1,15}$")
ALLOWED = {"helper", "kernel-dkms", "upower", "dns", "wifi-hotspot", "app-update"}


def run_tool(title, tool, *args, timeout=900):
    print(f"【{title}】开始", flush=True)
    try:
        result = subprocess.run(
            ["/usr/bin/python3", "-I", str(TOOLS / tool), *args],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            errors="replace", timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired:
        print(f"【{title}】操作超时。", flush=True)
        return False
    except OSError as exc:
        print(f"【{title}】无法启动：{exc}", flush=True)
        return False
    text = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
    print(text or f"【{title}】返回状态 {result.returncode}", flush=True)
    return result.returncode == 0


def install_helper():
    title = "显卡与键盘授权组件"
    source = TOOLS / "gpu-mode-helper.py"
    print(f"【{title}】开始", flush=True)
    try:
        info = source.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022):
            raise RuntimeError("内置授权组件不是安全的 root 文件。")
        if HELPER.exists() and HELPER.is_symlink():
            raise RuntimeError("拒绝覆盖授权辅助程序的符号链接。")
        parent = HELPER.parent.stat()
        if parent.st_uid != 0 or parent.st_mode & 0o022:
            raise RuntimeError("授权辅助程序目录的属主或权限不安全。")
        temporary = HELPER.with_name(HELPER.name + ".mrid6-new")
        if temporary.exists() or temporary.is_symlink():
            raise RuntimeError("存在未完成的授权组件安装临时文件。")
        backup = None
        if HELPER.exists():
            backup = Path("/var/lib/mrid6-module/backups") / datetime.now().strftime(
                "helper-%Y%m%d-%H%M%S-%f")
            backup.mkdir(parents=True, mode=0o700)
            shutil.copy2(HELPER, backup / HELPER.name)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(temporary, flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as out, open(source, "rb") as inp:
                shutil.copyfileobj(inp, out)
                out.flush()
                os.fsync(out.fileno())
                os.fchmod(out.fileno(), 0o755)
                os.fchown(out.fileno(), 0, 0)
            os.replace(temporary, HELPER)
        except BaseException:
            try:
                temporary.unlink()
            except OSError:
                pass
            raise
    except (OSError, RuntimeError) as exc:
        print(f"【{title}】未完成：{exc}", flush=True)
        return False
    suffix = f"原版本备份：{backup}" if backup else "未发现旧版本"
    print(f"【{title}】已安装（{suffix}）；当前显卡模式、固定颜色、亮度和正在运行的灯效不受影响。", flush=True)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--actions", required=True)
    parser.add_argument("--upstream")
    args = parser.parse_args()
    uid_text = os.environ.get("PKEXEC_UID", "")
    if os.geteuid() != 0 or not uid_text.isdigit():
        raise SystemExit("仅允许通过桌面授权执行。")
    uid = int(uid_text)
    if uid == 0:
        raise SystemExit("不能以 root 桌面用户执行。")
    try:
        user = pwd.getpwuid(uid)
    except KeyError:
        raise SystemExit("无法确认桌面用户。")
    if not USER_RE.fullmatch(user.pw_name):
        raise SystemExit("不支持的桌面用户名。")
    actions = args.actions.split(",")
    if any(action not in ALLOWED for action in actions):
        raise SystemExit("包含未知操作。")
    if len(actions) != len(set(actions)):
        raise SystemExit("操作列表包含重复项目。")
    if "wifi-hotspot" in actions and not DEVICE_RE.fullmatch(args.upstream or ""):
        raise SystemExit("无效的上游 Wi-Fi 网卡。")

    failed = []
    for action in actions:
        if action == "helper":
            ok = install_helper()
        elif action == "kernel-dkms":
            ok = run_tool("内核驱动（DKMS）", "install-kernel-dkms.py")
        elif action == "upower":
            ok = run_tool("UPower 电源服务", "repair-upower.py", timeout=90)
        elif action == "dns":
            ok = run_tool("DNS 与 NetworkManager", "fix-resolved-dns.py", "--apply", timeout=180)
        elif action == "wifi-hotspot":
            ok = run_tool(
                "Wi‑Fi 热点（WiFi-Share）", "restore-network.py", "--hotspot",
                "--upstream", args.upstream, "--user", user.pw_name, timeout=360,
            )
        elif action == "app-update":
            ok = run_tool("应用更新", "update-application.py", timeout=1500)
        else:
            ok = False
        if not ok:
            failed.append(action)
    if failed:
        print("未完成的修复项：" + "、".join(failed), flush=True)
        return 1
    print("系统修复操作已完成。", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:
        print(f"系统修复异常：{exc}", file=sys.stderr, flush=True)
        raise SystemExit(1)
