#!/usr/bin/python3 -I
"""Opt-in restoration of the tested Wi-Fi sharing (hotspot) setup."""

import argparse
from datetime import datetime
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shutil
import subprocess

ROOT = Path(__file__).resolve().parent
PROFILE = "5012d988-a027-49ea-b467-fd51262b5d7a"
ENV = dict(os.environ, LC_ALL="C")


def run(*args, check=True, quiet=False):
    result = subprocess.run(args, check=check, capture_output=True, text=True, env=ENV, timeout=35)
    if result.stdout and not quiet:
        print(result.stdout.strip())
    return result


def disable_ap_station_autoconnect(runner=run):
    """Disable only auto-connect for ordinary Wi-Fi profiles pinned to ap0."""
    result = runner("/usr/bin/nmcli", "-g", "UUID", "connection", "show", quiet=True)
    changed = []
    try:
        for uuid in result.stdout.splitlines():
            details = runner(
                "/usr/bin/nmcli", "-g",
                "connection.interface-name,802-11-wireless.mode,connection.autoconnect",
                "connection", "show", "uuid", uuid, quiet=True,
            )
            if details.returncode != 0:
                continue
            fields = details.stdout.splitlines()
            if len(fields) != 3:
                continue
            interface, mode, autoconnect = fields
            if interface != "ap0" or mode == "ap" or autoconnect.lower() not in ("yes", "是"):
                continue
            runner("/usr/bin/nmcli", "connection", "modify", "uuid", uuid,
                   "connection.autoconnect", "no", quiet=True)
            changed.append((uuid, autoconnect))
    except Exception:
        for uuid, autoconnect in reversed(changed):
            runner("/usr/bin/nmcli", "connection", "modify", "uuid", uuid,
                   "connection.autoconnect", autoconnect, check=False, quiet=True)
        raise
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hotspot", action="store_true")
    parser.add_argument("--upstream", default="wlan0")
    parser.add_argument("--user", help="热点配置允许使用的桌面用户名")
    args = parser.parse_args()
    if not args.hotspot:
        parser.error("请使用 --hotspot 恢复热点；DNS 使用 fix-resolved-dns.py。")
    if os.geteuid() != 0:
        raise SystemExit("请使用 sudo / pkexec 运行。")
    if args.hotspot:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,15}", args.upstream):
            raise SystemExit("无效接口名")
        uid = int(os.environ.get("PKEXEC_UID", os.environ.get("SUDO_UID", os.getuid())))
        user = pwd.getpwnam(args.user) if args.user else pwd.getpwuid(uid)
        if user.pw_uid == 0:
            raise SystemExit("请使用 --user 指定桌面用户，不能是 root。")
        for tool in ("iw", "nmcli", "dnsmasq", "nft", "ufw"):
            if not shutil.which(tool):
                raise SystemExit("缺少依赖：" + tool)
        if not Path("/usr/lib/mrid6-module/mrid6-module-tools/network/wifi-share-interface").is_file():
            raise SystemExit("缺少随“驯龙高手”软件包安装的热点接口组件，请重新安装软件包。")
        run("/usr/bin/systemctl", "is-active", "NetworkManager.service")
        # Do not change the radio or activate anything while restoring configuration.
        info = run("/usr/bin/iw", "dev", args.upstream, "info").stdout
        if not re.search(r"type managed\b", info):
            raise SystemExit("上游必须是无线客户端接口。")
        match = re.search(r"channel (\d+) \((\d+) MHz\)", info)
        if not match:
            raise SystemExit("请先连接上游 Wi-Fi，再恢复热点。")
        channel, frequency = map(int, match.groups())
        if not (2400 < frequency < 2500 or 5000 < frequency < 5900):
            raise SystemExit("只支持已测试的 2.4/5GHz 上游。")
        capabilities = run("/usr/bin/iw", "list", quiet=True).stdout
        combinations = capabilities.split("valid interface combinations:", 1)[-1]
        if not re.search(r"#\{ AP \}", combinations):
            raise SystemExit("驱动未报告 AP 并发支持，请人工检查 iw list。")
        existing = run("/usr/bin/nmcli", "-g",
                       "connection.interface-name,802-11-wireless.mode,802-11-wireless.ssid,ipv4.method,ipv4.addresses,802-11-wireless-security.key-mgmt",
                       "connection", "show", "uuid", PROFILE, check=False)
        if existing.returncode == 0:
            fields = existing.stdout.strip().splitlines()
            expected = ["ap0", "ap", "CachyOS-Hotspot", "shared", "10.42.0.1/24", "wpa-psk"]
            if fields != expected:
                raise SystemExit("现有热点 UUID 的接口、SSID、安全或共享设置不符，停止以免覆盖。")
        else:
            # Reject overlapping routes on a fresh install; preserve other network setups.
            routes = json.loads(run("/usr/bin/ip", "-j", "-4", "route").stdout)
            subnet = ipaddress.ip_network("10.42.0.0/24")
            for route in routes:
                dst = route.get("dst", "default")
                if dst != "default" and subnet.overlaps(ipaddress.ip_network(dst)):
                    raise SystemExit("热点网段与现有路由重叠：" + dst)
    state = Path("/var/lib/mrid6-module/backups") / datetime.now().strftime("hotspot-%Y%m%d-%H%M%S-%f")
    state.mkdir(parents=True, mode=0o700)
    file_records = []
    ufw_added = []
    profile_created = False
    pre_down_created = False
    service_was_active = run("/usr/bin/systemctl", "is-active", "wifi-share-interface.service", check=False).returncode == 0
    service_was_enabled = run("/usr/bin/systemctl", "is-enabled", "wifi-share-interface.service", check=False).returncode == 0
    ap_existed = Path("/sys/class/net/ap0").exists()
    previous_profile = None
    changed_ap_profiles = []
    if existing.returncode == 0:
        previous_profile = run("/usr/bin/nmcli", "-g",
                               "connection.autoconnect,802-11-wireless.band,802-11-wireless.channel",
                               "connection", "show", "uuid", PROFILE).stdout.strip().splitlines()

    def install(source, target, mode):
        target = Path(target)
        present = target.exists() or target.is_symlink()
        saved = state / f"{len(file_records):02d}-{target.name}"
        if present:
            shutil.copy2(target, saved, follow_symlinks=False)
        file_records.append((target, saved, present))
        target.parent.mkdir(parents=True, exist_ok=True)
        # Replace links rather than writing through an unexpected existing link.
        temporary = target.with_name(target.name + ".mrid6-" + str(os.getpid()))
        temporary.write_bytes(source)
        temporary.chmod(mode)
        temporary.replace(target)

    link = Path("/etc/NetworkManager/dispatcher.d/pre-down.d/90-wifi-share")
    if link.exists() or link.is_symlink():
        if not link.is_symlink() or os.readlink(link) != "../90-wifi-share":
            raise SystemExit("已有不同的 pre-down 挂钩，未覆盖：" + str(link))
    rules = [
        ["allow", "in", "on", "ap0", "proto", "udp", "from", "0.0.0.0/0", "to", "any", "port", "67", "comment", "WiFi-Share DHCP"],
        ["allow", "in", "on", "ap0", "proto", "udp", "from", "10.42.0.0/24", "to", "10.42.0.1", "port", "53", "comment", "WiFi-Share DNS UDP"],
        ["allow", "in", "on", "ap0", "proto", "tcp", "from", "10.42.0.0/24", "to", "10.42.0.1", "port", "53", "comment", "WiFi-Share DNS TCP"],
        ["route", "allow", "in", "on", "ap0", "out", "on", args.upstream, "from", "10.42.0.0/24", "to", "0.0.0.0/0", "comment", "WiFi-Share internet"],
    ]
    psk = None
    try:
        config = {"upstream": args.upstream, "ap": "ap0", "profile": PROFILE}
        install((json.dumps(config) + "\n").encode(), "/etc/mrid6-module/wifi-share.json", 0o644)
        # The interface helper is part of the fixed toolkit installed by the
        # package; only the NetworkManager hook is deployed to /etc here.
        install((ROOT / "network" / "90-wifi-share").read_bytes(),
                "/etc/NetworkManager/dispatcher.d/90-wifi-share", 0o755)
        service = (ROOT / "network/wifi-share-interface.service").read_text().replace(
            "wlan0.device", args.upstream + ".device")
        install(service.encode(), "/etc/systemd/system/wifi-share-interface.service", 0o644)
        # NetworkManager only delivers pre-down to this subdirectory.
        if not link.is_symlink():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to("../90-wifi-share")
            pre_down_created = True
        if existing.returncode != 0:
            # Reinstallation generates a new password; never keep live credentials in the source.
            psk = secrets.token_urlsafe(15)
            run("/usr/bin/nmcli", "connection", "add", "type", "wifi", "ifname", "ap0", "con-name", "WiFi-Share",
                "connection.uuid", PROFILE, "connection.permissions", "user:" + user.pw_name,
                "connection.autoconnect", "no", "ssid", "CachyOS-Hotspot", "802-11-wireless.mode", "ap",
                "802-11-wireless.band", "a" if frequency > 5000 else "bg", "802-11-wireless.channel", str(channel),
                "802-11-wireless-security.key-mgmt", "wpa-psk", "802-11-wireless-security.proto", "rsn",
                "802-11-wireless-security.pairwise", "ccmp", "802-11-wireless-security.group", "ccmp",
                "802-11-wireless-security.psk", psk, "ipv4.method", "shared", "ipv4.addresses", "10.42.0.1/24",
                "ipv4.never-default", "yes", "ipv6.method", "disabled")
            profile_created = True
        run("/usr/bin/nmcli", "connection", "modify", "uuid", PROFILE, "connection.autoconnect", "no",
            "802-11-wireless.band", "a" if frequency > 5000 else "bg", "802-11-wireless.channel", str(channel))
        changed_ap_profiles = disable_ap_station_autoconnect()
        for rule in rules:
            result = run("/usr/bin/ufw", *rule, quiet=True)
            text = result.stdout + result.stderr
            print(text.strip() or "UFW rule already present.")
            if "Skipping adding existing rule" not in text:
                ufw_added.append(rule)
        run("/usr/bin/systemctl", "daemon-reload")
        run("/usr/bin/systemctl", "enable", "--now", "wifi-share-interface.service")
    except Exception:
        print("恢复未完成，正在回滚本次新增内容；备份保留在：" + str(state), flush=True)
        for rule in reversed(ufw_added):
            run("/usr/bin/ufw", "--force", "delete", *rule, check=False, quiet=True)
        if profile_created:
            run("/usr/bin/nmcli", "connection", "delete", "uuid", PROFILE, check=False, quiet=True)
        elif previous_profile:
            run("/usr/bin/nmcli", "connection", "modify", "uuid", PROFILE,
                "connection.autoconnect", previous_profile[0],
                "802-11-wireless.band", previous_profile[1],
                "802-11-wireless.channel", previous_profile[2], check=False, quiet=True)
        for uuid, autoconnect in changed_ap_profiles:
            run("/usr/bin/nmcli", "connection", "modify", "uuid", uuid,
                "connection.autoconnect", autoconnect, check=False, quiet=True)
        if not service_was_active:
            run("/usr/bin/systemctl", "stop", "wifi-share-interface.service", check=False, quiet=True)
        if not service_was_enabled:
            run("/usr/bin/systemctl", "disable", "wifi-share-interface.service", check=False, quiet=True)
        if pre_down_created:
            link.unlink(missing_ok=True)
        for target, saved, present in reversed(file_records):
            target.unlink(missing_ok=True)
            if present:
                shutil.copy2(saved, target, follow_symlinks=False)
        run("/usr/bin/systemctl", "daemon-reload", check=False, quiet=True)
        if not service_was_active:
            interface = Path("/sys/class/net/ap0")
            if not ap_existed and interface.exists():
                run("/usr/bin/iw", "dev", "ap0", "del", check=False, quiet=True)
        raise
    if psk:
        print("新热点密码（请自行保存）：" + psk)
    print("热点配置已恢复，不自动启动热点，也不切换上游网络。备份：" + str(state))
    if changed_ap_profiles:
        print(f"已关闭 {len(changed_ap_profiles)} 个绑定 ap0 的普通 Wi‑Fi 配置的自动连接；未断开现有连接。")
    print("桌面用户可在网络菜单连接 WiFi-Share；如接口暂未出现，请重启后再试。")


if __name__ == "__main__":
    main()
