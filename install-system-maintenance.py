#!/usr/bin/python3 -I
"""Install the fixed-scope, root-owned repair dispatcher and its bundled tools.

Run as the desktop user.  The fixed copies are only installed/updated when
missing or different, so a repeated installation does not needlessly prompt
for a password and an interrupted repair set is completed next time.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import stat
import subprocess

DISPATCHER = Path("/usr/lib/mrid6-module/mrid6-module-maintenance.py")
HELPER = Path("/usr/lib/mrid6-module/mrid6-gpu-mode-helper.py")
TOOLKIT = Path("/usr/lib/mrid6-module/mrid6-module-tools")
POWER_SCRIPT = Path("/usr/lib/mrid6-module/power-profile-sync.py")
POWER_UNIT = Path("/usr/lib/systemd/user/mrid6-power-profile-sync.service")
LOCAL_ROOT = Path("/usr/lib/mrid6-module")
SYSTEM_UNIT_PARENT = Path("/usr/lib/systemd/user")
FILES = {
    "gpu-mode-helper.py": 0o755,
    "install-kernel-dkms.py": 0o755,
    "update-application.py": 0o755,
    "bitland-mifs-wmi.c": 0o644,
    "Makefile": 0o644,
    "dkms.conf.in": 0o644,
    "repair-upower.py": 0o755,
    "fix-resolved-dns.py": 0o755,
    "restore-network.py": 0o755,
    "network/90-wifi-share": 0o755,
    "network/wifi-share-interface": 0o755,
    "network/wifi-share-interface.service": 0o644,
}


def safe_local_parent():
    """Verify /usr/lib before creating /usr/lib/mrid6-module on a fresh system."""
    parent = LOCAL_ROOT.parent
    try:
        resolved = parent.resolve(strict=True)
        info = parent.stat()
    except OSError as exc:
        raise RuntimeError("系统安装目录不存在或不安全：" + str(parent)) from exc
    if (str(resolved) != str(parent) or info.st_uid != 0
            or info.st_mode & 0o022 or not stat.S_ISDIR(info.st_mode)):
        raise RuntimeError("系统安装目录不安全：" + str(parent))
    return resolved


def ensure_root_dir(path, mode=0o755):
    allowed_parent = safe_local_parent() if path == LOCAL_ROOT else path.parent
    try:
        info = path.lstat()
    except FileNotFoundError:
        path.mkdir(mode=mode)
        os.chown(path, 0, 0)
        os.chmod(path, mode)
        return
    except OSError as exc:
        raise RuntimeError("无法检查系统安装目录：" + str(path)) from exc
    if (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != 0 or info.st_gid != 0 or stat.S_IMODE(info.st_mode) != mode):
        raise RuntimeError("系统安装目录的属主或权限不安全：" + str(path))


def safe_root():
    safe_local_parent()
    info = LOCAL_ROOT.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise RuntimeError("系统安装目录不安全：" + str(LOCAL_ROOT))
    if info.st_uid != 0 or info.st_gid != 0 or info.st_mode & 0o022:
        raise RuntimeError("系统安装目录不安全：" + str(LOCAL_ROOT))
    return LOCAL_ROOT


def dir_ready(path):
    try:
        info = path.lstat()
    except OSError:
        return False
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and info.st_gid == 0
            and not info.st_mode & 0o022)


def matches(existing, source, mode):
    try:
        info = existing.lstat()
    except OSError:
        return False
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_gid != 0
            or stat.S_IMODE(info.st_mode) != mode):
        return False
    try:
        return existing.read_bytes() == source.read_bytes()
    except OSError:
        return False


def install_targets(source):
    targets = []
    for relative, mode in FILES.items():
        targets.append((TOOLKIT / relative, source / relative, mode))
    targets.append((HELPER, source / "gpu-mode-helper.py", 0o755))
    targets.append((DISPATCHER, source / "system_maintenance_dispatcher.py", 0o755))
    targets.append((POWER_SCRIPT, source / "power-profile-sync.py", 0o644))
    targets.append((POWER_UNIT, source / "mrid6-power-profile-sync.service", 0o644))
    return targets


def needs_install(source):
    try:
        safe_root()
    except (OSError, RuntimeError):
        return True
    if not dir_ready(TOOLKIT) or not dir_ready(TOOLKIT / "network"):
        return True
    if not SYSTEM_UNIT_PARENT.is_dir() or POWER_UNIT.is_symlink():
        return True
    return any(not matches(destination, from_source, mode)
               for destination, from_source, mode in install_targets(source))


def install_file(source, destination, mode):
    # Never follow an existing link in a privileged install path.
    if destination.exists() and destination.is_symlink():
        raise RuntimeError("拒绝覆盖系统修复组件中的符号链接：" + str(destination))
    temporary = destination.with_name(destination.name + ".mrid6-new")
    if temporary.exists() or temporary.is_symlink():
        raise RuntimeError("存在未完成的安装临时文件：" + str(temporary))
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(temporary, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as out, open(source, "rb") as inp:
            shutil.copyfileobj(inp, out)
            out.flush()
            os.fsync(out.fileno())
            os.fchmod(out.fileno(), mode)
            os.fchown(out.fileno(), 0, 0)
        os.replace(temporary, destination)
    except BaseException:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise


def verify_source(source):
    for relative in (*FILES, "system_maintenance_dispatcher.py",
                     "power-profile-sync.py", "mrid6-power-profile-sync.service"):
        current = source
        for part in Path(relative).parts:
            current = current / part
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise RuntimeError("安装源不能包含符号链接：" + str(current))
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError("安装源不是普通文件：" + str(current))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?")
    parser.add_argument("--if-needed", action="store_true",
                        help="不安装也不请求授权；组件不一致时以状态 10 退出")
    args = parser.parse_args()
    if args.source is not None:
        try:
            source = Path(args.source).resolve(strict=True)
        except OSError as exc:
            raise RuntimeError("找不到随应用安装的修复组件：" + str(exc)) from exc
        verify_source(source)
    elif os.geteuid() == 0 and not args.if_needed:
        source = Path(__file__).resolve().parent
        verify_source(source)
    else:
        raise SystemExit("缺少随应用安装的系统修复组件。")
    if args.if_needed:
        return 10 if needs_install(source) else 0
    if os.geteuid() != 0:
        if not needs_install(source):
            print("系统修复组件已是最新。", flush=True)
            return
        if not Path("/usr/bin/pkexec").is_file():
            raise RuntimeError("缺少 polkit（pkexec），无法安装系统修复组件。")
        raise SystemExit(subprocess.call([
            "/usr/bin/pkexec", "/usr/bin/python3", "-I", str(Path(__file__).resolve()), str(source),
        ]))
    safe_local_parent()
    ensure_root_dir(LOCAL_ROOT)
    safe_root()
    # Install tools before the dispatcher so it never observes a partial set.
    ensure_root_dir(TOOLKIT)
    ensure_root_dir(TOOLKIT / "network")
    # /usr/lib/systemd/user is owned by the systemd package; verify it rather
    # than creating it, and never write through a symlink.
    try:
        unit_parent = SYSTEM_UNIT_PARENT.lstat()
    except OSError as exc:
        raise RuntimeError("缺少系统用户单元目录：" + str(SYSTEM_UNIT_PARENT)) from exc
    if (stat.S_ISLNK(unit_parent.st_mode) or not stat.S_ISDIR(unit_parent.st_mode)
            or unit_parent.st_uid != 0 or unit_parent.st_mode & 0o022):
        raise RuntimeError("系统用户单元目录不安全：" + str(SYSTEM_UNIT_PARENT))
    changed = False
    for destination, from_source, mode in install_targets(source):
        if not matches(destination, from_source, mode):
            install_file(from_source, destination, mode)
            changed = True
    print("已安装系统修复组件（仅 root 可修改）。" if changed else "系统修复组件已是最新。", flush=True)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as error:
        print(str(error), flush=True)
        raise SystemExit(1)
