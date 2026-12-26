#!/usr/bin/python3 -I
"""Install the MRID6 module for the kernel that is running right now.

DKMS keeps it rebuilding on later kernel/header upgrades.  The settings page
also calls this installer with no arguments after an upgrade to retry building
the module for the new running kernel.  No driver is unloaded and no reboot is
performed here.
"""

from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

SOURCE = Path(__file__).resolve().parent
PACKAGE = "mrid6-bitland"
MODULES_ROOT = Path("/lib/modules")
ENV = dict(os.environ, LC_ALL="C", PATH="/usr/bin:/usr/sbin")


def kernel_headers_package(kernel, modules_root):
    try:
        pkgbase = (modules_root / kernel / "pkgbase").read_text(encoding="utf-8").strip()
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
    return tuple(int(part) for part in re.findall(r"\d+", kernel))


def newer_kernels_with_headers(kernel, modules_root):
    """Find installed newer same-flavor kernels with headers for a clear hint."""
    package = kernel_headers_package(kernel, modules_root)
    key = kernel_version_key(kernel)
    if not package or not key:
        return []
    try:
        entries = list(modules_root.iterdir())
    except OSError:
        return []
    found = []
    for entry in entries:
        if entry.name == kernel or not entry.is_dir():
            continue
        if not (entry / "build" / "Makefile").is_file():
            continue
        if kernel_headers_package(entry.name, modules_root) != package:
            continue
        candidate = kernel_version_key(entry.name)
        if candidate and candidate > key:
            found.append((candidate, entry.name))
    return [name for _candidate, name in sorted(found)]

# Kept separate from main() so the command sequence can be checked without
# root, a real kernel or a package manager.
def pending_reboot_error(kernel, modules_root):
    """Explain why the running kernel cannot be repaired before a reboot."""
    build = modules_root / kernel / "build" / "Makefile"
    if build.is_file():
        return None
    newer = newer_kernels_with_headers(kernel, modules_root)
    if not newer:
        return None
    target = newer[-1]
    return (
        "未找到当前运行内核 " + kernel + " 的 headers（" + str(build) + "）。"
        "较新的内核 " + target + " 的 headers 已安装；不能为正在运行的旧内核 "
        + kernel + " 补装匹配的 headers（软件源通常只提供新内核版本）。"
        "请保存工作并重启进入 " + target + "，重启后如驱动仍未就绪再运行“修复内核驱动”。"
    )


def install_kernel(
    kernel,
    *,
    modules_root=MODULES_ROOT,
    installed_modules_root=Path("/usr/lib/modules"),
    usr_src_root=Path("/usr/src"),
    backup_root=Path("/var/lib/mrid6-module/backups"),
    source_dir=SOURCE,
    run=subprocess.run,
    which=shutil.which,
):
    build = modules_root / kernel / "build" / "Makefile"

    def command(args, **kwargs):
        options = {"env": ENV, "timeout": 600, "capture_output": True,
                   "text": True, "errors": "replace", "check": False}
        options.update(kwargs)
        return run(args, **options)

    def require(*args, **kwargs):
        result = command(args, **kwargs)
        if result.returncode != 0:
            text = "\n".join(
                part.strip() for part in (result.stdout or "", result.stderr or "") if part.strip()
            )
            raise RuntimeError(text or "命令失败：" + " ".join(args))
        return result

    def require_pacman(package):
        result = command([
            "/usr/bin/pacman", "-S", "--needed", "--noconfirm", package,
        ])
        if result.returncode != 0:
            text = "\n".join(
                part.strip() for part in (result.stdout or "", result.stderr or "") if part.strip()
            )
            raise RuntimeError(
                "无法安装 " + package + "（需要联网并配置好软件源）：" + (text or "pacman 安装失败")
            )

    lines = []

    def say(text):
        lines.append(text)
        print(text, flush=True)

    if not build.is_file():
        headers_package = kernel_headers_package(kernel, modules_root)
        hint = ("sudo pacman -S " + headers_package) if headers_package else "当前内核的 headers 包"
        missing = (
            "未找到当前运行内核 " + kernel + " 的 headers（" + str(build) + "）。"
        )
        pending_error = pending_reboot_error(kernel, modules_root)
        if pending_error:
            raise RuntimeError(pending_error)
        if not headers_package:
            raise RuntimeError(missing + "当前内核没有已知的 headers 包，请先安装匹配的 headers。")
        installed = command(["/usr/bin/pacman", "-Q", headers_package])
        if installed.returncode == 0:
            version = (installed.stdout.strip() or headers_package)
            raise RuntimeError(
                missing + "系统已安装 " + version + "，但它与当前运行内核 " + kernel
                + " 不匹配；软件源不会为旧内核降级 headers。请重启进入已安装的新内核后再检查或修复。"
            )
        say("当前内核缺少 headers，正在尝试从软件源安装 " + headers_package + "（需要联网）…")
        try:
            require_pacman(headers_package)
        except RuntimeError as exc:
            raise RuntimeError(
                missing + "请先安装匹配的 headers（例如 " + hint + "），再重新点击“修复内核驱动”。"
                + "\n" + str(exc)
            ) from exc
        if not build.is_file():
            installed = command(["/usr/bin/pacman", "-Q", headers_package])
            detail = ""
            if installed.returncode == 0 and installed.stdout.strip():
                detail = "已安装的 " + installed.stdout.strip() + " 与当前运行内核不匹配；"
            raise RuntimeError(
                missing + detail + "软件源没有提供当前运行内核的 headers。"
                "如果已安装较新的内核，请重启进入新内核后再检查或修复。"
            )
    kernels = [kernel]

    contents = {name: (source_dir / name).read_bytes()
                for name in ("bitland-mifs-wmi.c", "Makefile", "dkms.conf.in")}
    digest = hashlib.sha256(b"".join(contents.values())).hexdigest()[:12]
    version = "2026.12.20." + digest
    destination = usr_src_root / f"{PACKAGE}-{version}"
    config = contents.pop("dkms.conf.in").decode().replace("@VERSION@", version).encode()
    contents["dkms.conf"] = config
    if destination.is_symlink():
        raise RuntimeError("DKMS 源码目录不能是符号链接：" + str(destination))
    if destination.exists():
        if any(not (destination / name).is_file() or (destination / name).is_symlink() or
               (destination / name).read_bytes() != data for name, data in contents.items()):
            raise RuntimeError("已有不同内容的 DKMS 源码目录，停止以免覆盖：" + str(destination))
    else:
        destination.mkdir(mode=0o755)
        for name, data in contents.items():
            path = destination / name
            path.write_bytes(data)
            path.chmod(0o644)

    if not which("dkms", path=ENV["PATH"]):
        say("未安装 DKMS，正在从软件源安装（需要联网）…")
        require_pacman("dkms")
        if not which("dkms", path=ENV["PATH"]):
            raise RuntimeError("DKMS 安装后仍未找到 /usr/bin/dkms。")
    status = require("/usr/bin/dkms", "status", "-m", PACKAGE, "-v", version).stdout
    if not status.strip():
        require("/usr/bin/dkms", "add", "-m", PACKAGE, "-v", version)
    # Build for the running kernel before replacing any installed module.
    for target_kernel in kernels:
        require("/usr/bin/dkms", "build", "-m", PACKAGE, "-v", version, "-k", target_kernel)

    backup = backup_root / datetime.now().strftime("dkms-%Y%m%d-%H%M%S-%f")
    backup.mkdir(parents=True, mode=0o700)
    records = []
    try:
        for target_kernel in kernels:
            # Retire only the old manual override. DKMS keeps its own module
            # under updates/dkms; leaving the manual copy can mask DKMS updates.
            directory = installed_modules_root / target_kernel / "updates"
            for module in directory.glob("bitland-mifs-wmi.ko*"):
                saved = backup / target_kernel / module.name
                saved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(module, saved)
                records.append((module, saved))
                module.unlink()
            require("/usr/bin/dkms", "install", "--force", "-m", PACKAGE, "-v", version,
                    "-k", target_kernel)
            require("/usr/bin/depmod", "-a", target_kernel)
            resolved = require("/usr/bin/modinfo", "-k", target_kernel, "-n",
                               "bitland_mifs_wmi").stdout.strip()
            if "/updates/dkms/" not in resolved:
                raise RuntimeError("未选中 DKMS 模块：" + resolved)
    except Exception:
        for module, saved in records:
            shutil.copy2(saved, module)
        for target_kernel in kernels:
            command(["/usr/bin/depmod", "-a", target_kernel], timeout=60)
        raise
    say(f"DKMS 已安装到当前运行内核 {kernels[0]}，后续内核/headers 升级会由 DKMS 尝试自动重建。")
    say("未卸载或重载当前驱动；新构建在下次启动当前内核时生效。")
    say("原手动模块备份：" + str(backup))
    return 0, "\n".join(lines)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args:
        raise SystemExit("This installer takes no arguments.")
    board_path = Path("/sys/class/dmi/id/board_name")
    vendor_path = Path("/sys/class/dmi/id/board_vendor")
    try:
        board = board_path.read_text(encoding="utf-8").strip()
        vendor = vendor_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise SystemExit("无法读取机型信息，未安装驱动：" + str(exc))
    if vendor != "MECHREVO" or not board.startswith("MRID6"):
        raise SystemExit("此驱动安装程序只适用于已验证的 MECHREVO MRID6。")
    if os.geteuid() != 0:
        raise SystemExit(subprocess.call([
            "/usr/bin/pkexec", "/usr/bin/python3", "-I", str(Path(__file__).resolve()),
        ]))
    try:
        install_kernel(os.uname().release)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
        print("内核驱动修复未完成：" + str(exc), file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
