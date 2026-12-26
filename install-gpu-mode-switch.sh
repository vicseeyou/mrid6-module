#!/usr/bin/env bash
set -euo pipefail

source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
app_dir="${HOME}/.local/lib/mrid6-gpu-mode-switch"
desktop_dir="${HOME}/.local/share/applications"
state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/mrid6-module"
stamp="$(date +%Y%m%d-%H%M%S-%N)"

if [[ $EUID -eq 0 ]]; then
  echo '请以桌面用户运行，不要 sudo 整个脚本。' >&2
  exit 1
fi
missing=()
/usr/bin/python3 -c 'import gi; gi.require_version("Gtk", "4.0"); from gi.repository import Gtk' 2>/dev/null || missing+=(gtk4)
/usr/bin/python3 -c 'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk' 2>/dev/null || missing+=(gtk3)
/usr/bin/python3 -c 'import gi; gi.require_version("AyatanaAppIndicator3", "0.1"); from gi.repository import AyatanaAppIndicator3' 2>/dev/null || missing+=(libayatana-appindicator)
if (( ${#missing[@]} )); then
  printf '缺少运行依赖：%s\n请先执行：sudo pacman -S --needed python python-gobject gtk3 gtk4 polkit libayatana-appindicator desktop-file-utils\n' "${missing[*]}" >&2
  exit 1
fi
# The power-profile installer is bundled so the settings page never depends on
# this source directory after installation.
for bundled in install-power-profile-sync.sh power-profile-sync.py mrid6-power-profile-sync.service \
  mrid6-plasmashell-launcher.sh packaging/plasma-nm/libplasmanm_internal.so; do
  [[ -f "$source_dir/$bundled" ]] || { echo "缺少内置文件：$bundled" >&2; exit 1; }
done
# Install the root-owned fixed-scope maintenance toolkit (and root helper) first.
# It skips pkexec when all root copies already match the source; if this exits
# without root components, the settings page reports them as unavailable.
toolkit_dir="$(mktemp -d "${TMPDIR:-/tmp}/mrid6-toolkit.XXXXXX")"
trap 'rm -rf -- "$toolkit_dir"' EXIT
for toolkit_file in gpu-mode-helper.py system_maintenance_dispatcher.py install-kernel-dkms.py \
  update-application.py \
  bitland-mifs-wmi.c Makefile dkms.conf.in repair-upower.py fix-resolved-dns.py \
  restore-network.py power-profile-sync.py mrid6-power-profile-sync.service \
  network/90-wifi-share network/wifi-share-interface network/wifi-share-interface.service; do
  mkdir -p "$toolkit_dir/$(dirname "$toolkit_file")"
  cp -- "$source_dir/$toolkit_file" "$toolkit_dir/$toolkit_file"
done
if /usr/bin/python3 -I "$source_dir/install-system-maintenance.py" "$toolkit_dir"; then
  toolkit_status=0
else
  toolkit_status=$?
  echo "系统修复组件未安装（状态 $toolkit_status）；界面仍会安装，可在应用内“设置与修复”中重新加载。" >&2
fi
rm -rf -- "$toolkit_dir"
trap - EXIT
if [[ -d "$app_dir" ]]; then
  backup="$state_dir/ui-$stamp"
  mkdir -p "$backup"
  cp -a "$app_dir" "$backup/"
  if [[ -f "$desktop_dir/mrid6-gpu-mode-switch.desktop" ]]; then
    cp -a "$desktop_dir/mrid6-gpu-mode-switch.desktop" "$backup/"
  fi
  printf 'UI backup: %s\n' "$backup"
fi
mkdir -p "$app_dir/tools" "$app_dir/plasma-nm" "$desktop_dir"
install -m 0644 "$source_dir/gpu-mode-switch.py" "$app_dir/gpu-mode-switch.py"
install -m 0644 "$source_dir/app_icon.py" "$app_dir/app_icon.py"
install -m 0644 "$source_dir/long.svg" "$app_dir/long.svg"
install -m 0644 "$source_dir/keyboard_light_panel.py" "$app_dir/keyboard_light_panel.py"
install -m 0644 "$source_dir/keyboard_effects.py" "$app_dir/keyboard_effects.py"
install -m 0644 "$source_dir/privileged_session.py" "$app_dir/privileged_session.py"
install -m 0644 "$source_dir/tray-app.py" "$app_dir/tray-app.py"
install -m 0644 "$source_dir/ui_theme.py" "$app_dir/ui_theme.py"
install -m 0644 "$source_dir/maintenance_panel.py" "$app_dir/maintenance_panel.py"
install -m 0644 "$source_dir/system_maintenance.py" "$app_dir/system_maintenance.py"
install -m 0644 "$source_dir/app_updater.py" "$app_dir/app_updater.py"
install -m 0644 "$source_dir/install-power-profile-sync.sh" "$app_dir/tools/install-power-profile-sync.sh"
install -m 0644 "$source_dir/power-profile-sync.py" "$app_dir/tools/power-profile-sync.py"
install -m 0644 "$source_dir/mrid6-power-profile-sync.service" "$app_dir/tools/mrid6-power-profile-sync.service"
install -m 0755 "$source_dir/mrid6-plasmashell-launcher.sh" "$app_dir/mrid6-plasmashell-launcher"
install -m 0644 "$source_dir/packaging/plasma-nm/libplasmanm_internal.so" "$app_dir/plasma-nm/libplasmanm_internal.so"
rm -rf -- "$app_dir/__pycache__"

# User-level Plasma drop-in for the source-install fallback: load the bundled
# patched plasma-nm library only while system plasma-nm is 6.8.4.
plasma_dropin="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/plasma-plasmashell.service.d/mrid6-plasma-nm.conf"
mkdir -p "$(dirname "$plasma_dropin")"
cat > "$plasma_dropin" <<EOF
[Service]
ExecStart=
ExecStart=$app_dir/mrid6-plasmashell-launcher
EOF
if command -v systemctl >/dev/null 2>&1; then
  systemctl --user daemon-reload >/dev/null 2>&1 || true
fi
icon_name="org.mrid6.GpuModeSwitch"
icon_dir="${HOME}/.local/share/icons/hicolor"
mkdir -p "$icon_dir/scalable/apps"
install -m 0644 "$source_dir/long.svg" "$icon_dir/scalable/apps/${icon_name}.svg"
if command -v rsvg-convert >/dev/null 2>&1; then
  for size in 48 128 256; do
    mkdir -p "$icon_dir/${size}x${size}/apps"
    rsvg-convert -w "$size" -h "$size" "$source_dir/long.svg" \
      -o "$icon_dir/${size}x${size}/apps/${icon_name}.png"
  done
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -f -t "$icon_dir" >/dev/null 2>&1 || true
fi
# Remove the retired read-only power card when upgrading an older UI.
rm -f -- "$app_dir/power_status_panel.py"

cat > "$desktop_dir/mrid6-gpu-mode-switch.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=驯龙高手
Name[en]=Dragon Tamer
Comment=管理 MRID6 显卡模式与键盘灯；关闭窗口后继续在托盘后台运行
Exec=/usr/bin/python3 "$app_dir/gpu-mode-switch.py"
Icon=org.mrid6.GpuModeSwitch
Terminal=false
Categories=Settings;HardwareSettings;
Keywords=驯龙高手;显卡;键盘灯;MRID6;蛟龙;
StartupNotify=true
StartupWMClass=org.mrid6.GpuModeSwitch
EOF
chmod 0644 "$desktop_dir/mrid6-gpu-mode-switch.desktop"

# Allow selecting the tray icon directly from the KDE tray (also keeps the
# existing D-Bus activation of the main application intact).
cat > "$desktop_dir/mrid6-tray.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=驯龙高手托盘
Exec=/usr/bin/python3 "$app_dir/tray-app.py"
Icon=org.mrid6.GpuModeSwitch
Terminal=false
NoDisplay=true
Categories=Settings;HardwareSettings;
EOF
chmod 0644 "$desktop_dir/mrid6-tray.desktop"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$desktop_dir" >/dev/null 2>&1 || true
fi
if command -v kbuildsycoca6 >/dev/null 2>&1; then
  kbuildsycoca6 --noincremental >/dev/null 2>&1 || true
elif command -v kbuildsycoca5 >/dev/null 2>&1; then
  kbuildsycoca5 --noincremental >/dev/null 2>&1 || true
fi

# Tailscale is delivered by its own package; remove only the retired entries
# previously installed by this script so no stale launcher remains.
rm -f -- "$desktop_dir/mrid6-tailscale.desktop" "$app_dir/tailscale-app.py" "$app_dir/tailscale_panel.py"
desktop_folder="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
if [[ -n "$desktop_folder" && -L "$desktop_folder/mrid6-tailscale.desktop" ]]; then
  rm -f -- "$desktop_folder/mrid6-tailscale.desktop"
fi
printf 'Installed: 驯龙高手 (application menu)\n'
