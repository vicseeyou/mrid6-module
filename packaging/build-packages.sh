#!/usr/bin/env bash
# Build local pacman packages from this source tree into the project dist/ directory.
# Run as the desktop user; do not use sudo for makepkg.
set -euo pipefail
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
out="$root/dist"
build="${TMPDIR:-/tmp}/mrid6-pkgbuild-$$"
cleanup() { rm -rf -- "$build"; }
trap cleanup EXIT

if [[ $EUID -eq 0 ]]; then
  echo '请以桌面用户运行 makepkg，不要 sudo。' >&2
  exit 1
fi
mkdir -p "$out"

# mrid6-gpu-mode-switch: PKGBUILD 从 startdir/../.. 读取源码，因此复制一份
# 临时源码树以保证构建不污染原目录，也不会写入生成物。
mkdir -p "$build/main/packaging/mrid6-gpu-mode-switch"
cp -a "$root/packaging/mrid6-gpu-mode-switch/PKGBUILD" \
      "$root/packaging/mrid6-gpu-mode-switch/mrid6-gpu-mode-switch.install" \
      "$build/main/packaging/mrid6-gpu-mode-switch/"
for file in gpu-mode-switch.py app_icon.py long.svg keyboard_light_panel.py \
  keyboard_effects.py privileged_session.py tray-app.py ui_theme.py \
  maintenance_panel.py system_maintenance.py app_updater.py install-system-maintenance.py \
  gpu-mode-helper.py system_maintenance_dispatcher.py install-kernel-dkms.py \
  update-application.py \
  bitland-mifs-wmi.c Makefile dkms.conf.in repair-upower.py fix-resolved-dns.py \
  restore-network.py install-power-profile-sync.sh power-profile-sync.py \
  mrid6-power-profile-sync.service mrid6-plasmashell-launcher.sh; do
  cp -a "$root/$file" "$build/main/"
done
mkdir -p "$build/main/packaging/plasma-nm/plasma-plasmashell.service.d"
cp -a "$root/packaging/plasma-nm/libplasmanm_internal.so" \
  "$build/main/packaging/plasma-nm/"
cp -a "$root/packaging/plasma-nm/plasma-plasmashell.service.d/mrid6-plasma-nm.conf" \
  "$build/main/packaging/plasma-nm/plasma-plasmashell.service.d/"
mkdir -p "$build/main/network"
cp -a "$root/network/90-wifi-share" "$root/network/wifi-share-interface" \
      "$root/network/wifi-share-interface.service" "$build/main/network/"
(cd "$build/main/packaging/mrid6-gpu-mode-switch" && \
  makepkg -f --nodeps --noconfirm)

# makepkg 会在 .BUILDINFO 记录构建机已安装的全部软件包；公开前移除它并同步更新 .MTREE。
built=( "$build/main/packaging/mrid6-gpu-mode-switch"/mrid6-gpu-mode-switch-*.pkg.tar.zst )
if [[ ${#built[@]} -ne 1 ]]; then
  echo "找不到唯一的构建软件包：${built[*]}" >&2
  exit 1
fi
/usr/bin/python3 "$root/packaging/strip-buildinfo.py" "${built[0]}"

rm -f "$out"/mrid6-gpu-mode-switch-*.pkg.tar.*
cp -a "${built[0]}" "$out/"
/usr/bin/python3 "$root/packaging/make-update-manifest.py" \
  "$out/$(basename -- "${built[0]}")" "$root/updates/latest.json"

printf '\nBuilt package in %s:\n' "$out"
ls -lh "$out"/mrid6-gpu-mode-switch-*.pkg.tar.* "$root/updates/latest.json"
