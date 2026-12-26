#!/usr/bin/env bash
set -Eeuo pipefail

if [[ $EUID -eq 0 ]]; then
  echo '请以桌面用户运行，不要 sudo 整个脚本。' >&2
  exit 1
fi

source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
app_dir="$HOME/.local/lib/mrid6-module"
unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/mrid6-module"
stamp="$(date +%Y%m%d-%H%M%S-%N)"
backup="$state_dir/power-sync-$stamp"
script="$app_dir/power-profile-sync.py"
unit="$unit_dir/mrid6-power-profile-sync.service"
was_active=0
was_enabled=0
had_script=0
had_unit=0
completed=0

mkdir -p "$app_dir" "$unit_dir" "$backup"
if [[ -e "$script" ]]; then cp -a "$script" "$backup/"; had_script=1; fi
if [[ -e "$unit" ]]; then cp -a "$unit" "$backup/"; had_unit=1; fi

if systemctl --user is-active --quiet mrid6-power-profile-sync.service; then
  was_active=1
fi
if systemctl --user is-enabled --quiet mrid6-power-profile-sync.service; then
  was_enabled=1
fi

rollback() {
  local status=$?
  if (( completed == 0 )); then
    if (( had_script )); then cp -a "$backup/power-profile-sync.py" "$script"; else rm -f -- "$script"; fi
    if (( had_unit )); then cp -a "$backup/mrid6-power-profile-sync.service" "$unit"; else rm -f -- "$unit"; fi
    systemctl --user daemon-reload || true
    if (( was_active )); then
      systemctl --user restart mrid6-power-profile-sync.service || true
    else
      systemctl --user stop mrid6-power-profile-sync.service || true
      if (( ! was_enabled )); then
        systemctl --user disable mrid6-power-profile-sync.service || true
      fi
    fi
    printf 'Install failed; prior files were restored. Backup: %s\n' "$backup" >&2
  fi
  exit "$status"
}
trap rollback ERR

install -m 0644 "$source_dir/power-profile-sync.py" "$script.new"
sed "s|^ExecStart=.*|ExecStart=/usr/bin/python3 $script|" "$source_dir/mrid6-power-profile-sync.service" > "$unit.new"
mv -f -- "$script.new" "$script"
mv -f -- "$unit.new" "$unit"

systemctl --user daemon-reload

if (( was_active )); then
  systemctl --user restart mrid6-power-profile-sync.service
else
  systemctl --user enable --now mrid6-power-profile-sync.service
fi
completed=1
trap - ERR

systemctl --user --no-pager --full status mrid6-power-profile-sync.service
printf '\n运行副本：%s\n服务备份：%s\n' "$script" "$backup"
