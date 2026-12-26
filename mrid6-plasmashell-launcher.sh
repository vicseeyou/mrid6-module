#!/bin/sh
# Start plasmashell with the bundled patched plasma-nm library only when the
# installed plasma-nm package is still the compatible 6.8.4 version. If the
# system package is upgraded or the bundled library is missing/corrupt, exec
# the stock binary without LD_LIBRARY_PATH so Plasma still starts normally.
set -eu

self_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
private_lib="$self_dir/plasma-nm/libplasmanm_internal.so"
private_sha=d28502e5ba3f11382021fc031cf059a6514066258f16f116bc2b16b4fa1c9932
plasma_nm_version=$(/usr/bin/pacman -Q plasma-nm 2>/dev/null | /usr/bin/awk '{print $2}' || true)
plasma_workspace_version=$(/usr/bin/pacman -Q plasma-workspace 2>/dev/null | /usr/bin/awk '{print $2}' || true)

case "$plasma_nm_version:$plasma_workspace_version" in
  6.8.4-*:6.8.4-*)
    if [ -f "$private_lib" ] && [ "$(/usr/bin/sha256sum "$private_lib" 2>/dev/null | /usr/bin/awk '{print $1}' || true)" = "$private_sha" ]; then
      LD_LIBRARY_PATH="$self_dir/plasma-nm${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
        exec /usr/bin/plasmashell "$@"
    fi
    ;;
esac
exec /usr/bin/plasmashell "$@"
