# plasma-nm 热点补丁（已内置于“驯龙高手”包）

本目录保存 `plasma-nm 6.8.4` 的最小本地补丁、重建配置和随
`mrid6-gpu-mode-switch` 一起分发的私有库副本。KDE 通用“热点 / 创建热点”按钮的修复
已经随驯龙高手主包安装；**不需要**再单独安装 `plasma-nm` 本地包，也不要替换系统
`plasma-nm` 文件。

## 改动内容

`0001-hotspot-use-upstream-channel.patch` 只修改 `libs/handler.cpp` 的
`Handler::createHotspotInternal()`：

1. 优先选同一物理无线设备上处于空闲状态、支持 AP 模式的接口（例如 `ap0`），
   不再在创建临时热点时替换正在联网的 `wlan0`。
2. 为 AP 热点写入当前上游 station 的实际频段和信道（例如按上游频率换算后写入对应的
   `band` 和 `channel`），覆盖 Plasma 默认未设置 band/channel 导致 NetworkManager
   选 2.4 GHz 信道 1 的行为。
3. 如果同一张无线网卡没有空闲 AP 接口，则取消本次热点创建，避免断开当前上游。
4. 保留原有临时（volatile）连接、WPA2、IPv4 shared 和停止热点逻辑。

补丁不保存密码，不需要开机自启或额外管理员权限；原有 `WiFi-Share` 配置仍可作为
备用手动入口。KDE 临时热点只在本次运行期间有效，重新启动后在网络菜单再次点击“热点”
即可；Wi‑Fi 信道同步和断开前保护仍由 `mrid6-gpu-mode-switch` 软件包的
`/etc/NetworkManager/dispatcher.d/90-wifi-share` 处理已保存的 `WiFi-Share` 配置。

## 随主包加载的方式

- `libplasmanm_internal.so` 是已按补丁构建好的私有库，安装到
  `/usr/lib/mrid6-gpu-mode-switch/plasma-nm/libplasmanm_internal.so`，不覆盖
  `/usr/lib/libplasmanm_internal.so`。
- `mrid6-plasmashell-launcher.sh` 安装为
  `/usr/lib/mrid6-gpu-mode-switch/mrid6-plasmashell-launcher`，systemd 用户 drop-in
  `plasma-plasmashell.service.d/mrid6-plasma-nm.conf` 把 `plasma-plasmashell.service`
  的启动命令指向该脚本。
- 启动器只在 `pacman -Q plasma-nm` 与 `pacman -Q plasma-workspace` 版本均为 `6.8.4-*`
  且私有库 SHA-256 匹配时设置 `LD_LIBRARY_PATH` 加载私有库；任一包升级到其他版本
  （如 6.8.5、6.9）或私有库缺失/损坏时，直接启动系统 `plasmashell`，不影响 Plasma 登录。
- 安装或升级后需要注销重新登录，或执行
  `systemctl --user restart plasma-plasmashell.service`，让新的启动器生效。

## 重建补丁库（维护者）

仅在需要修改补丁或升级 `plasma-nm` 时使用，要求 `base-devel`、CMake/Ninja 和
Qt6/KF6/Plasma 开发包：

```bash
# 在 mrid6-module 根目录执行；先准备 6.8.4 源码包或允许 makepkg 下载
./packaging/build-plasma-nm.sh
./packaging/build-packages.sh
sudo pacman -U dist/mrid6-gpu-mode-switch-*.pkg.tar.zst
```

`build-plasma-nm.sh` 在临时目录运行 `makepkg`，从构建出的 `plasma-nm` 包中提取
`usr/lib/libplasmanm_internal.so` 更新到本目录的私有库，然后重建
`mrid6-gpu-mode-switch` 包。脚本不会把替换包安装到系统，也不会写入 `dist/`。
如果已经下载好上游源码包，可指定
`PLASMA_NM_TARBALL=/path/to/plasma-nm-6.8.4.tar.xz` 离线构建。

构建依赖与 CachyOS 原包相同：`cmake`、`extra-cmake-modules`、`ninja`、Qt6/KF6/
Plasma 开发包，以及可选的 `openconnect` 头文件（没有它时 CMake 会跳过 OpenConnect
VPN 插件，其他文件照常构建）。OpenConnect 插件行为与官方包保持一致。

## 校验与回退

- 私有库 SHA-256：`d28502e5ba3f11382021fc031cf059a6514066258f16f116bc2b16b4fa1c9932`
- 补丁 SHA-256：`7576cb30830dba1e12b4ee85497611eeb6d87c46e2cdaaa4323f2edc0166df0b`
- 上游源码：KDE plasma-nm 6.8.4
  `https://download.kde.org/stable/plasma/6.8.4/plasma-nm-6.8.4.tar.xz`
- 源码 SHA-256：`74111ea898fa1fc5f72c895f22a261d1c8c2a4990ba6b4991be7458258570ced`

验证：

```bash
pacman -Q plasma-nm mrid6-gpu-mode-switch
pacman -Qkk plasma-nm mrid6-gpu-mode-switch
systemctl --user show plasma-plasmashell.service -p ExecStart -p DropInPaths
```

当前桌面会话中可确认实际加载的是私有库（而不是系统 `/usr/lib/libplasmanm_internal.so`）：

```bash
tr '\0' '\n' < /proc/$(pgrep -x plasmashell | head -1)/environ | grep '^LD_LIBRARY_PATH='
grep libplasmanm_internal.so /proc/$(pgrep -x plasmashell | head -1)/maps
```

需要临时回到未修补行为时，删除用户配置或系统包中的 drop-in（只影响下次重启后的
Plasma，不改系统 `plasma-nm`）：

```bash
sudo rm /usr/lib/systemd/user/plasma-plasmashell.service.d/mrid6-plasma-nm.conf
systemctl --user daemon-reload
systemctl --user restart plasma-plasmashell.service
```

升级或卸载 `mrid6-gpu-mode-switch` 会移除该 drop-in 和私有库；不会修改或降级系统的
`plasma-nm` 软件包。
