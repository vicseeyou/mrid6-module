#!/usr/bin/env bash
set -Eeuo pipefail

source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ -d /var/lib/dkms/mrid6-bitland ]]; then
  # Once DKMS owns the driver, a manual override must not mask future rebuilds.
  exec /usr/bin/python3 -I "$source_dir/install-kernel-dkms.py"
fi
kernel_release="${1:-$(uname -r)}"
module="${source_dir}/bitland-mifs-wmi.ko"
destination="/usr/lib/modules/${kernel_release}/updates/bitland-mifs-wmi.ko"
kernel_build="/lib/modules/${kernel_release}/build"
cleanup() {
  make -C "$kernel_build" M="$source_dir" clean >/dev/null 2>&1 || true
}
trap cleanup EXIT

"$source_dir/build-module.sh" "$kernel_release"
if [[ ! -f "$module" ]]; then
  echo "Build did not produce $module" >&2
  exit 1
fi

sudo install -D -o root -g root -m 0644 "$module" "$destination"
sudo depmod -a "$kernel_release"
printf '\nInstalled override for kernel %s:\n%s\n' "$kernel_release" "$destination"
printf 'Reboot to load it. The currently running module is not replaced live.\n'
