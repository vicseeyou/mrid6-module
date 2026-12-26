#!/usr/bin/env bash
set -Eeuo pipefail

source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
kernel=$(uname -r)
module="$source_dir/bitland-mifs-wmi.ko"
override="/usr/lib/modules/$kernel/updates/bitland-mifs-wmi.ko"
config="$HOME/.config/powerdevilrc"
state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/mrid6-module"
config_backup="$state_dir/powerdevilrc.before"
override_backup="$state_dir/bitland-mifs-wmi.ko.before"
log="$state_dir/apply-and-check.log"
committed=0
override_replaced=0
config_existed=0

mkdir -p "$state_dir"
exec > >(tee "$log") 2>&1
echo "=== MRID6 profile fix and three-mode validation ==="
echo "Kernel: $kernel"

if ! sudo -v; then
	echo 'Administrator authorization failed.'
	exit 1
fi

if [ "$(cat /sys/class/power_supply/ADP1/online 2>/dev/null || echo 0)" != 1 ]; then
	echo 'AC power is not connected; cannot safely test the performance mode.'
	exit 1
fi

if [[ -f "$config" ]]; then
  cp -a "$config" "$config_backup"
  config_existed=1
fi

check_mode() {
	local expected_name=$1 expected_platform=$2 expected_epp=$3
	local platform ppd bad=0
	platform=$(cat /sys/firmware/acpi/platform_profile)
	ppd=$(powerprofilesctl get)
	printf '%s: ppd=%s platform=%s ' "$expected_name" "$ppd" "$platform"
	if [ "$ppd" != "$expected_name" ] || [ "$platform" != "$expected_platform" ]; then
		bad=1
	fi
	for f in /sys/devices/system/cpu/cpufreq/policy*/energy_performance_preference; do
		[ "$(cat "$f")" = "$expected_epp" ] || {
			printf 'EPP mismatch at %s=%s ' "$f" "$(cat "$f")"
			bad=1
		}
	done
	if [ "$bad" -eq 0 ]; then
		printf 'all CPU policies EPP=%s OK\n' "$expected_epp"
		return 0
	fi
	return 1
}

rollback() {
	local status=$?
  if [ "$committed" -ne 1 ]; then
    echo 'Validation/install did not complete; restoring original driver and config.'
		systemctl --user stop plasma-powerdevil.service 2>/dev/null || true
		sudo systemctl stop power-profiles-daemon.service 2>/dev/null || true
		sudo modprobe -r bitland_mifs_wmi 2>/dev/null || true
    if [ "$override_replaced" -eq 1 ]; then
      if [ -f "$override_backup" ]; then
        sudo install -D -m 0644 "$override_backup" "$override"
      else
        sudo rm -f "$override"
      fi
    fi
		sudo depmod -a "$kernel" 2>/dev/null || true
		sudo modprobe bitland_mifs_wmi 2>/dev/null || true
    if [ "$config_existed" -eq 1 ] && [ -f "$config_backup" ]; then
      cp -a "$config_backup" "$config"
    fi
	fi
	sudo systemctl start power-profiles-daemon.service 2>/dev/null || true
  if [ "$committed" -ne 1 ]; then
		powerprofilesctl set balanced >/dev/null 2>&1 || true
	fi
	systemctl --user start plasma-powerdevil.service 2>/dev/null || true
	exit "$status"
}
trap rollback EXIT

echo 'Loading patched module for a live test…'
systemctl --user stop plasma-powerdevil.service
sudo systemctl stop power-profiles-daemon.service
sudo modprobe -r bitland_mifs_wmi
sudo insmod "$module"

choices=$(cat /sys/firmware/acpi/platform_profile_choices)
echo "Platform choices: $choices"
if [ "$choices" != 'low-power balanced performance' ]; then
	echo 'Unexpected platform choices; aborting.'
	exit 1
fi

sudo systemctl start power-profiles-daemon.service
sleep 1

for spec in 'power-saver low-power power' 'balanced balanced balance_performance' 'performance performance performance'; do
	read -r name platform epp <<< "$spec"
	echo "Switching to $name…"
	if ! powerprofilesctl set "$name"; then
		echo "powerprofilesctl returned an error for $name."
		exit 1
	fi
	sleep 1
	check_mode "$name" "$platform" "$epp" || exit 1
done

echo 'Installing the tested module for this kernel…'
sudo systemctl stop power-profiles-daemon.service
sudo modprobe -r bitland_mifs_wmi
if [ -f "$override" ]; then
  cp -a "$override" "$override_backup"
fi
sudo install -D -m 0644 "$module" "$override"
override_replaced=1
sudo depmod -a "$kernel"
sudo modprobe bitland_mifs_wmi
if [ "$(readlink -f "$(modinfo -n bitland_mifs_wmi)")" != "$(readlink -f "$override")" ]; then
	echo 'The module override did not become active.'
	exit 1
fi

kwriteconfig6 --file powerdevilrc --group AC --group Performance \
	--key PowerProfile performance
sudo systemctl start power-profiles-daemon.service
sleep 1
powerprofilesctl set balanced
powerprofilesctl set performance
sleep 1
check_mode performance performance performance || exit 1

systemctl --user start plasma-powerdevil.service
sleep 3
check_mode performance performance performance || exit 1
echo "PowerDevil AC setting: $(kreadconfig6 --file powerdevilrc --group AC --group Performance --key PowerProfile)"
echo "Loaded module: $(modinfo -n bitland_mifs_wmi)"

committed=1
echo '=== SUCCESS: all three profiles passed and performance remains active with PowerDevil running. ==='
