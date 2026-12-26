#!/usr/bin/python3 -I
"""Repair NetworkManager/resolved integration without restarting network services."""

import argparse
from datetime import datetime
import os
from pathlib import Path
import shutil
import subprocess


def run(*args):
    return subprocess.run(args, check=True, text=True, capture_output=True, timeout=25)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="实际修复；不带此参数只检查")
    options = parser.parse_args()
    resolv = Path("/etc/resolv.conf")
    stub = Path("/run/systemd/resolve/stub-resolv.conf")
    config = Path("/etc/NetworkManager/conf.d/90-mrid6-resolved.conf")
    print("resolv.conf:", resolv.resolve())
    run("/usr/bin/systemctl", "is-active", "systemd-resolved.service")
    run("/usr/bin/systemctl", "is-active", "NetworkManager.service")
    if not stub.is_file():
        raise SystemExit("systemd-resolved stub 文件缺失，停止；先安装/启动 systemd-resolved。")
    if not options.apply:
        print("检查完成，使用 --apply 修复。")
        return
    config_ok = False
    if config.is_file():
        values = {line.strip() for line in config.read_text(encoding="utf-8").splitlines()
                  if line.strip() and not line.lstrip().startswith("#")}
        config_ok = {"dns=systemd-resolved", "rc-manager=symlink"} <= values
    resolv_ok = resolv.is_symlink() and resolv.resolve() == stub.resolve()
    if resolv_ok and config_ok:
        print("DNS 配置已是最新，无需修改。")
        return
    if os.geteuid() != 0:
        raise SystemExit("请使用 sudo / pkexec 执行 --apply。")
    backup = Path("/var/lib/mrid6-module/backups") / datetime.now().strftime("dns-%Y%m%d-%H%M%S-%f")
    backup.mkdir(parents=True, mode=0o700)
    paths = [(resolv, backup / "resolv.conf"), (config, backup / "90-mrid6-resolved.conf")]
    existed = []
    for path, saved in paths:
        present = path.exists() or path.is_symlink()
        existed.append(present)
        if present:
            shutil.copy2(path, saved, follow_symlinks=False)
    print("Backup:", backup, flush=True)
    try:
        config.parent.mkdir(parents=True, exist_ok=True)
        # Select resolved explicitly; symlink mode leaves its stub link intact.
        config.write_text("[main]\ndns=systemd-resolved\nrc-manager=symlink\n")
        config.chmod(0o644)
        temporary = Path("/etc/.mrid6-resolv-" + str(os.getpid()))
        try:
            temporary.symlink_to(stub)
            temporary.replace(resolv)
        finally:
            temporary.unlink(missing_ok=True)
        run("/usr/bin/nmcli", "general", "reload", "conf")
        # This validates normal DNS while leaving Wi-Fi and the AP running.
        run("/usr/bin/getent", "ahosts", "www.baidu.com")
    except Exception:
        for (path, saved), present in zip(paths, existed):
            path.unlink(missing_ok=True)
            if present:
                shutil.copy2(saved, path, follow_symlinks=False)
        subprocess.run(["/usr/bin/nmcli", "general", "reload", "conf"], timeout=25)
        raise
    print("已修复；未重启网络服务。请用 resolvectl status 和 getent ahosts 验证。")


if __name__ == "__main__":
    main()
