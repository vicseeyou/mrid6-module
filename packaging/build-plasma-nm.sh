#!/usr/bin/env bash
# Rebuild the standalone patched plasma-nm package in a temporary directory,
# then refresh the private library bundled by mrid6-gpu-mode-switch.
# Run as the desktop user; do not use sudo for makepkg.
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
bundle="$root/packaging/plasma-nm/libplasmanm_internal.so"
build="$(mktemp -d "${TMPDIR:-/tmp}/mrid6-plasma-nm-XXXXXX")"
cleanup() { rm -rf -- "$build"; }
trap cleanup EXIT

if [[ $EUID -eq 0 ]]; then
  echo '请以桌面用户运行 makepkg，不要 sudo。' >&2
  exit 1
fi
if ! command -v makepkg >/dev/null 2>&1; then
  echo '找不到 makepkg；请先安装 base-devel。' >&2
  exit 1
fi

mkdir -p "$build/packaging/plasma-nm"
cp -a "$root/packaging/plasma-nm/PKGBUILD" \
      "$root/packaging/plasma-nm/0001-hotspot-use-upstream-channel.patch" \
      "$build/packaging/plasma-nm/"
if [[ -n "${PLASMA_NM_TARBALL:-}" ]]; then
  cp -a -- "$PLASMA_NM_TARBALL" "$build/packaging/plasma-nm/plasma-nm-6.8.4.tar.xz"
fi

(cd "$build/packaging/plasma-nm" && makepkg -f --nodeps --noconfirm)
pkg=( "$build"/packaging/plasma-nm/plasma-nm-6.8.4-*.pkg.tar.* )
bsdtar -xf "${pkg[0]}" -C "$build" usr/lib/libplasmanm_internal.so
install -m 0644 "$build/usr/lib/libplasmanm_internal.so" "$bundle"

printf '\nUpdated bundled private library: %s\n' "$bundle"
sha256sum "$bundle"
echo 'Now rebuild mrid6-gpu-mode-switch with ./packaging/build-packages.sh.'
