#!/usr/bin/python3 -I
"""Return a manually launched UPower daemon to its packaged systemd service."""

import os
from pathlib import Path
import select
import signal
import subprocess
import sys


def run(*args, check=True):
    return subprocess.run(args, check=check, text=True, capture_output=True, timeout=30)


def main():
    if len(sys.argv) != 1:
        raise SystemExit("This repair takes no arguments.")
    if os.geteuid() != 0:
        raise SystemExit(subprocess.call([
            "/usr/bin/pkexec", "/usr/bin/python3", "-I", str(Path(__file__).resolve()),
        ]))
    service_pid = int(run("/usr/bin/systemctl", "show", "upower.service", "-p", "MainPID", "--value").stdout)
    owner = run(
        "/usr/bin/busctl", "--system", "call", "org.freedesktop.DBus", "/org/freedesktop/DBus",
        "org.freedesktop.DBus", "GetConnectionUnixProcessID", "s", "org.freedesktop.UPower",
        check=False,
    )
    if owner.returncode == 0:
        owner_pid = int(owner.stdout.split()[1])
        if owner_pid != service_pid:
            pidfd = os.pidfd_open(owner_pid)
            try:
                # Verify the exact executable after pinning the process. Do not
                # signal a similar name or a PID reused after a daemon exits.
                executable = Path(f"/proc/{owner_pid}/exe").resolve(strict=True)
                if executable != Path("/usr/lib/upowerd").resolve(strict=True):
                    raise SystemExit("UPower 的总线拥有者不是系统 upowerd，未终止它。")
                signal.pidfd_send_signal(pidfd, signal.SIGTERM)
                if not select.select([pidfd], [], [], 10)[0]:
                    raise SystemExit("手动启动的 UPower 未正常退出，未强制终止。")
            finally:
                os.close(pidfd)
    run("/usr/bin/systemctl", "start", "upower.service")
    run("/usr/bin/systemctl", "is-active", "upower.service")
    service_pid = int(run("/usr/bin/systemctl", "show", "upower.service", "-p", "MainPID", "--value").stdout)
    owner = run(
        "/usr/bin/busctl", "--system", "call", "org.freedesktop.DBus", "/org/freedesktop/DBus",
        "org.freedesktop.DBus", "GetConnectionUnixProcessID", "s", "org.freedesktop.UPower",
    )
    if not service_pid or int(owner.stdout.split()[1]) != service_pid:
        raise SystemExit("UPower 尚未由正式服务持有，请检查 systemctl status upower。")
    print(f"UPower 已由正式 systemd 服务管理（PID {service_pid}），保留软件包的权限限制与自动重启。")


if __name__ == "__main__":
    main()
