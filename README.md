# 驯龙高手与 MRID6 系统工具

本目录保存 MRID6 专用驱动、电源档同步服务、桌面管理中心，以及 DNS 和 Wi-Fi 热点恢复脚本。
系统重装后的逐步操作见 [重装恢复指南](重装恢复指南.md)。

电源同步服务的运行副本安装在用户库目录，不依赖本源码目录。源码目录移动或删除后，已安装服务仍可运行；更新源码后需重新运行安装脚本。

## 安装方式

推荐安装 GitHub Releases 发布的 Arch/CachyOS 软件包（安装后不依赖源码目录），也可以从本目录源码构建本地包。仓库的主打包入口是 `packaging/build-packages.sh`，构建“驯龙高手”软件包；它已经内置 KDE 通用“热点”按钮修复（私有 `plasma-nm` 补丁库和 Plasma 用户服务启动器），**只需安装这一个包**即可。`packaging/build-plasma-nm.sh` 仅用于维护者重建这个私有库，不安装替换系统 `plasma-nm`，详见[热点补丁说明](packaging/plasma-nm/README.md)。

从 [GitHub Releases](https://github.com/vicseeyou/mrid6-module/releases/latest) 获取最新正式版安装包（附件名为 `mrid6-gpu-mode-switch-<版本>-x86_64.pkg.tar.zst`），下载后执行 `sudo pacman -U <下载的软件包路径>`。也可以在源码目录本地构建：

```bash
# 在 mrid6-module 目录
./packaging/build-packages.sh          # 生成本地 dist/mrid6-gpu-mode-switch-*.pkg.tar.zst（不入库）
sudo pacman -U dist/mrid6-gpu-mode-switch-*.pkg.tar.zst
```

GitHub Releases 中的 `mrid6-gpu-mode-switch-2026.12.26-2-x86_64.pkg.tar.zst` 已包含 KDE 通用“热点”按钮修复、键盘声音响应静音可见微光、Wi‑Fi 上游迁移修复、内核升级后的重启提示和应用内更新功能，**不需要再安装单独的 `plasma-nm` 本地包**。安装或升级后注销重新登录（或执行 `systemctl --user restart plasma-plasmashell.service`）即可生效。

### 内建的 KDE 热点修复

原版 `plasma-nm` 的通用“创建热点”不指定频段/信道，MT7921K 的 AP+station 并发必须同信道，因此会启动失败或占错接口。驯龙高手包内附带打过补丁的私有 `libplasmanm_internal.so`，并用 systemd 用户 drop-in 让 `plasma-plasmashell.service` 通过启动器加载它：只在系统 `plasma-nm` 和 `plasma-workspace` 同为 `6.8.4-*` 时启用，不覆盖系统文件；任一组件升级到其他版本后自动改用系统自带库，不影响 Plasma 登录。补丁在创建临时热点时优先选择同一无线电台的空闲 AP 接口 `ap0`，并读取 `wlan0` 当前上游频率换算成 band/channel。维护者重建方式见 [packaging/plasma-nm/README.md](packaging/plasma-nm/README.md)。

安装后，保留上游 Wi‑Fi，直接点击 KDE 网络菜单里的通用“热点”按钮即可：热点在 `ap0` 上按上游同一信道启动，`wlan0` 保持联网；再次点击同一按钮关闭。若系统 `plasma-nm` 升级到非 6.8.4 版本，本机热点修复会暂停生效，但 Plasma 正常启动且 `WiFi-Share` 备用入口仍可用；可用 `systemctl --user show plasma-plasmashell.service -p ExecStart -p DropInPaths` 确认启动器已启用。

`mrid6-gpu-mode-switch` 是“驯龙高手”完整软件包：它把界面、托盘、图标、电源档同步服务和仅 root 可写的 helper/修复工具一次性装进 `/usr/lib/...`，并把运行依赖（GTK4/GTK3、polkit、libayatana-appindicator、power-profiles-daemon、upower、networkmanager、dkms、iw、dnsmasq、nftables、ufw、iproute2、libpulse 等）写入 `depends`，全新 CachyOS 上执行 `pacman -U` 时会一起解决。若需要编译当前 CachyOS 内核的 DKMS 驱动，再安装对应 headers 包（例如 `linux-cachyos-headers` 或 `linux-cachyos-lts-headers`）；修复页也会在缺少当前内核 headers/DKMS 时尝试从已配置软件源补装（需要联网）。

如果这台电脑以前用源码脚本安装过：旧的 `~/.local/share/applications/mrid6-gpu-mode-switch.desktop` 等用户级菜单文件会优先于系统包菜单。请先备份再清理旧用户级安装后再从菜单打开新包：

```bash
rm -rf ~/.local/lib/mrid6-gpu-mode-switch
rm -f ~/.local/share/applications/mrid6-gpu-mode-switch.desktop \
      ~/.local/share/applications/mrid6-tray.desktop
# 桌面上的旧快捷方式（若存在）
rm -f ~/Desktop/mrid6-gpu-mode-switch.desktop
```

旧的 `~/.config/systemd/user/mrid6-power-profile-sync.service` 不需要手工删除，修复页点击“电源档同步服务”会自动备份并迁移。旧的 `/usr/local/libexec/mrid6-*` 不再被新包使用，可在确认新包工作正常后手动清理。

也可以从源码目录以桌面用户运行 `bash ./install-gpu-mode-switch.sh` 安装用户目录版本（不打包的备用方式；它只安装“驯龙高手”和系统修复组件；KDE 通用热点私有库启动器随 pacman 包安装，源码脚本不写入系统服务）。不要对安装脚本整体使用 `sudo`。安装后第一次打开“驯龙高手”会自动进入“设置与修复”页并勾选待处理项；各项需要时共享一次系统授权。

### 设置与修复页

应用内 **设置与修复** 页用于新系统或更新后加载功能，并显示每个固定组件当前是已就绪、需要处理还是暂不可用：

- 电源档同步服务（用户级，不需要管理员密码；会自动备份并移除旧的 `~/.local` 版本，改用软件包提供的 systemd 用户单元）
- 显卡与键盘授权组件（替换 root helper 文件，不改当前模式/亮度/灯效）
- 内核驱动（DKMS）：**只检查当前运行的内核**。内核升级后如果尚未重启，页面会提示“需要重启进入新内核”并禁用旧内核的修复按钮；请先重启进入新内核，不要尝试为旧内核补装 headers。重启后如当前内核的驱动没有自动重建，可点击每行右侧的“修复内核驱动”专用按钮重试；它只调用白名单里的 `install-kernel-dkms.py`，只构建当前 `uname -r`，缺少 headers 或 DKMS 时尝试从软件源安装（需要联网），不会卸载/重载当前驱动，也不会自动重启。新模块在下次启动当前内核时生效。
- UPower 正式服务
- DNS（NetworkManager + systemd-resolved）
- Wi‑Fi 热点恢复（WiFi-Share 备用配置、接口重建和信道同步，需选择已连接上游 Wi‑Fi 的网卡；通用“热点”按钮修复已内置于本软件包）
- 应用更新（顶部卡片，不在勾选列表中）：自动或手动检查 GitHub Releases 中的正式版本，确认后下载、校验并安装新版“驯龙高手”软件包；只更新本软件包，不自动重启

修复页只调用随软件包安装的固定组件（`/usr/lib/mrid6-module/mrid6-module-maintenance.py` 和 `/usr/lib/mrid6-module/mrid6-module-tools/`）；界面不执行自定义命令，不向 root 传路径或用户名，桌面用户名取自 pkexec。上方“安装所选修复”会先弹出确认说明再执行，并显示结果；首次打开会自动勾选需要处理的项目。DNS 已配置为由 NetworkManager 配合 systemd-resolved 管理；不要直接编辑 `/etc/resolv.conf`，它应指向 systemd-resolved stub。

“应用更新”卡片只访问固定的公开 GitHub Releases API `https://api.github.com/repos/vicseeyou/mrid6-module/releases/latest`；忽略草稿与预发布版本，只接受 `vYYYY.MM.DD-N` 标签和严格匹配版本号的唯一软件包附件（`mrid6-gpu-mode-switch-<版本>-x86_64.pkg.tar.zst`）。root 更新工具从该 Release 的固定 HTTPS 附件地址下载，校验版本、文件名、大小、SHA256（GitHub 附件 `digest`）和包内元数据后，再通过白名单工具执行 `pacman -U`；界面同样不向 root 传任意路径、版本或 URL。root 更新工具不接受参数、不从界面目录导入代码，并使用独立校验逻辑。更新完成后不会自动重启电脑或切换显卡模式，请重新打开“驯龙高手”并按提示注销重新登录或重启 Plasma。若尚未发布正式版本或网络不可用，检查更新会显示明确错误而不是继续下载。

## 日常使用

- 从应用菜单打开 **驯龙高手**，在“硬件控制”页管理显卡输出模式、键盘灯固定颜色/亮度，以及软件颜色循环和系统播放声音响应。窗口顶部的“硬件控制 / 设置与修复”切换器或右上角“菜单 → 设置与修复”可进入系统修复页。单区 RGB 灯效作用于整块键盘；声音响应只从默认播放设备的 monitor 读取，不用麦克风或录音文件。打开应用时输入一次系统密码完成授权，之后窗口内所有调整都不再重复输入密码。关闭主窗口只会隐藏到右下角托盘，灯效继续在后台运行；点击“停止并恢复”或从托盘/窗口菜单退出应用时停止灯效并恢复设置。
- 声音响应依赖系统中的 `pactl` 和 `parec`（Arch Linux 通常由 `libpulse` 提供）；它按播放音量/频段及低频起伏响应，不做歌词或音符识别。颜色亮度同时决定视觉亮度，静音或很轻时保留可见的最低亮度（避免键盘看起来像熄灭），有声音时再随音量变亮。
- 灯效运行时跟随 KDE、亮度快捷键和空闲策略的新亮度。亮度为 0 时暂停写颜色，恢复亮度后继续；停止灯效恢复原模式/颜色，保留运行期间 KDE 或快捷键设定的新亮度。没有外部亮度变化时恢复完整的启动前设置。
- 托盘进程异常退出或 Plasma 托盘暂时不可用时，主窗口会重新显示；托盘未准备好时不隐藏窗口。右上角“菜单”始终提供退出入口；退出会取消未完成的授权。
- 保留上游 Wi‑Fi 时，先在 KDE 网络菜单连接上游 Wi‑Fi，再点击网络菜单中的通用“热点”按钮。本软件包内建的修复会在同一无线电台的 `ap0` 上按上游当前频段/信道启动临时热点，`wlan0` 继续连接上游；再次点击同一按钮即可关闭热点。该临时热点不保存密码到源码，重启后需重新点击。若系统 `plasma-nm` 升级到非 6.8.4 版本，启动器会自动回退到系统库并保持 Plasma 正常启动，等本软件包适配后再恢复通用按钮修复。
- 已保存的 **WiFi-Share** 配置仍可作为手动备用入口：热点不开机自动广播；连接上游 Wi-Fi 后，dispatcher 会重建热点接口并同步 WiFi-Share 的频段/信道，上游断开前停止 WiFi-Share。不要在同一张网卡上把 AP 固定到与上游不同的信道，也不要在 `ap0` 上连接路由器。
- 电源档同步由软件包提供的用户服务运行（`/usr/lib/mrid6-module/power-profile-sync.py` + `/usr/lib/systemd/user/mrid6-power-profile-sync.service`）；旧的 `~/.local/lib/mrid6-module/` 副本会在修复页点击“电源档同步服务”时被备份并迁移掉。

## 文件结构

### 内核驱动

| 文件 | 用途 |
|---|---|
| `bitland-mifs-wmi.c` | MRID6 的 `bitland-mifs-wmi` WMI 驱动源代码。 |
| `Makefile` | Linux Kbuild 模块定义。 |
| `build-module.sh` | 使用 Clang/LLVM 为指定已安装内核和 headers 编译。 |
| `install-kernel-module.sh` | 编译并安装当前/指定内核的模块覆盖，运行 `depmod`；下次启动加载。 |
| `dkms.conf.in` / `install-kernel-dkms.py` | 将同一驱动交给 DKMS，在内核和 headers 更新后自动重建；自动选择目标内核的 GCC/Clang 工具链。 |

只在确认设备是适用的 MRID6、对应内核 headers 已安装后使用。推荐由桌面用户运行：

```bash
python3 -I ./install-kernel-dkms.py
```

安装程序通过 polkit 请求授权，只为当前运行内核（`uname -r`）构建；缺少当前内核 headers 或 DKMS 时会尝试从已配置的软件仓库安装（需要联网），失败时清楚报告缺少的包名。如果当前运行内核的 headers 已被内核升级替换、而系统已有同系列更新内核的 headers，脚本会拒绝为旧内核反复安装 headers，并提示先重启进入新内核。旧手动模块备份到 `/var/lib/mrid6-module/backups/dkms-<时间>/`，当前运行的模块不卸载、不热替换。DKMS 源码位于 root 持有的 `/usr/src/mrid6-bitland-<版本>/`，不依赖此项目目录。已使用 DKMS 时，旧的 `install-kernel-module.sh` 会转交 DKMS，避免手动模块覆盖自动重建结果。

内核升级后检查 `dkms status -m mrid6-bitland`；对应内核必须安装匹配的 headers，并确认状态为 `installed`。刚升级内核后尚未重启时，即使新内核的 DKMS 状态已是 `installed`，也要先重启进入新内核，再在设置与修复页确认当前内核状态；旧内核缺少 headers 时无法就地修复。未来内核若出现新的 API 变化，仍可能需要更新驱动源码；自动重建不能保证兼容所有未来内核。外部模块签名是否被信任取决于系统 Secure Boot 配置。

### 驯龙高手

| 文件 | 用途 |
|---|---|
| `gpu-mode-switch.py` | “驯龙高手”主窗口：硬件控制页与设置与修复页，含顶部页切换器和右上角菜单。 |
| `maintenance_panel.py` | 设置与修复页：项目状态、确认说明、执行结果和上游 Wi‑Fi 网卡选择。 |
| `system_maintenance.py` | 修复项目清单、只读状态检查、受限的 root 命令构造与执行。 |
| `app_updater.py` | 应用更新检查：读取固定的 GitHub Releases 最新正式版本、比较版本并返回界面状态；不执行安装。 |
| `update-application.py` | 仅 root 运行的更新工具：从项目 GitHub Releases 的固定 HTTPS 附件地址下载，校验文件名、版本、大小、SHA256（附件 `digest`）和包内元数据后调用 `pacman -U`；不接受参数，不自动重启。 |
| `install-system-maintenance.py` / `system_maintenance_dispatcher.py` | 从源码安装仅 root 可修改的固定修复组件，以及验收白名单修复 ID 的 root 分发器（软件包直接提供这些文件）。 |
| `app_icon.py` / `long.svg` | “驯龙高手”统一应用图标与窗口/托盘图标路径。 |
| `keyboard_light_panel.py` | 键盘灯卡片组件，供驯龙高手使用。 |
| `keyboard_effects.py` | 普通用户态的颜色循环和音频响应引擎，只把 RGB 帧交给受限 helper。 |
| `gpu-mode-helper.py` | 显卡模式和键盘灯 sysfs 属性的受限授权辅助程序；`session` 模式复用一次授权，灯效流仅接受限速 RGB 帧并在停止/断开时恢复原设置。 |
| `privileged_session.py` | 界面侧的单次授权长驻 helper 会话客户端，后续命令通过私有管道发送。 |
| `tray-app.py` | 右下角托盘部件：提供“打开驯龙高手”和“退出驯龙高手（停止灯效并恢复）”。 |
| `ui_theme.py` | 驯龙高手 GTK 样式。 |
| `install-gpu-mode-switch.sh` | 源码方式的桌面用户安装脚本：安装驯龙高手、托盘部件、菜单项、设置页内置安装器和仅 root 可修改的修复组件；仅在 root 组件缺失或不一致时请求一次管理员授权。 |
| `packaging/mrid6-gpu-mode-switch/` / `packaging/build-packages.sh` | “驯龙高手”本地 pacman 包的 PKGBUILD、安装消息和构建脚本（内含 KDE 热点修复私有库与启动器）；构建时自动移除 `.BUILDINFO` 并同步重建 `.MTREE`，产物只留在本地 `dist/`，不入库。 |
| `packaging/strip-buildinfo.py` / `packaging/publish-release.py` | 打包与发布辅助脚本：移除构建机的 `.BUILDINFO` 软件清单并同步重建 `.MTREE`；从本机令牌文件读取 GitHub Token，创建草稿 Release、上传软件包附件并核对大小与 SHA256 后才发布，失败时保持草稿不发布半成品。 |
| `updates/notes.txt` | GitHub Release 说明来源；发布脚本将其写入 Release 正文。 |
| `packaging/plasma-nm/` / `packaging/build-plasma-nm.sh` | 随主包分发的 `plasma-nm` 私有补丁库、补丁、重建 PKGBUILD 与说明；维护者重建用，不产生需要用户单独安装的包。 |

维护者发布（GitHub Releases）：先更新 `updates/notes.txt` 和版本号（`PKGBUILD`、`app_updater.py`、`update-application.py` 必须一致），运行 `./packaging/build-packages.sh` 生成本地包，然后以桌面用户执行 `./packaging/publish-release.py --package dist/mrid6-gpu-mode-switch-<版本>-x86_64.pkg.tar.zst`。脚本从令牌文件（`--token-file` 或 `MRID6_RELEASE_TOKEN_FILE`，不要通过命令行参数传 Token）读取 GitHub Token，先创建草稿 Release，上传附件并核对大小与 SHA256 后才正式发布；任何一步失败都不会发布半成品。安装包只保存在 Release 附件中，`dist/` 与旧更新清单不入库。

源码安装/更新（备用）：

```bash
bash ./install-gpu-mode-switch.sh
```

它会安装“驯龙高手”一个应用菜单入口。不要对安装脚本整体使用 `sudo`。安装不会切换显卡模式、重启电脑或自动启动任何网络服务。

软件包和源码安装都会部署同样的固定系统组件：root 持有的 `/usr/lib/mrid6-module/mrid6-module-maintenance.py` 分发器、`/usr/lib/mrid6-module/mrid6-gpu-mode-helper.py` 辅助程序，以及 `/usr/lib/mrid6-module/mrid6-module-tools/` 工具集（辅助程序副本、DKMS 源码/安装器、UPower/DNS/网络恢复脚本）。界面只传预定义的项目 ID 和已验证的上游网卡名，不向 root 传路径、命令或用户名；桌面用户名取自 pkexec。修复页不会自动重建当前进程的授权会话：更新授权辅助程序后，新启动的驯龙高手才使用新版本。源码安装脚本在全部 root 组件与源码一致时不再请求授权；只有 root 组件缺失或不一致时才一次性部署辅助程序与修复工具。

### 网络恢复

| 文件 | 用途 |
|---|---|
| `fix-resolved-dns.py` | 检查并按需修复 NetworkManager/systemd-resolved 的 DNS 接合；先备份，失败回滚，不重启网络服务。 |
| `restore-network.py` | 按显式参数恢复热点配置；不包含网络密码。 |
| `network/wifi-share-interface` | 启动时建立独立 AP 虚拟接口，不开启广播。 |
| `network/wifi-share-interface.service` | 开机重建 AP 接口的 oneshot 服务。 |
| `network/90-wifi-share` | 上游 Wi-Fi 变化时同步热点信道，并在上游断开前停热点。 |

检查/修复 DNS：

```bash
python3 -I ./fix-resolved-dns.py
sudo python3 -I ./fix-resolved-dns.py --apply
```

日常使用（已安装新版“驯龙高手”软件包）：

1. 先连接上游 Wi‑Fi。
2. 打开 KDE 网络菜单，点击顶部的通用“热点”按钮。内建修复会让 `ap0` 以与上游相同的频段/信道启动临时热点，`wlan0` 保持现有连接和默认路由；不要手动切换到另一个 2.4 GHz 信道。
3. 再次点击“热点”按钮即可关闭；临时热点使用 `~/.config/plasma-nm` 中的热点名称/密码配置，不写入源码或日志。

`restore-network.py` 保留为恢复 `WiFi-Share` 备用配置、接口重建、dispatcher 和防火墙规则的工具。需要手动备用入口时，把 `wlan0` 换成实际上游接口名：

```bash
sudo python3 -I ./restore-network.py --hotspot --upstream wlan0 --user "$USER"
```

如果当前普通 Wi‑Fi 被错误绑定在 `ap0` 上、`wlan0` 断开，脚本会先激活 `wlan0` 上同名配置再断开 `ap0` 的普通配置（可能短暂断网）；找不到同名配置或 `wlan0` 连不上时会保留当前连接并报错。

热点首次创建会生成新密码并显示一次；自行保存，不要写入源代码或公开日志。MT7921K 并发热点要求上游和热点同信道；脚本会拒绝不支持的网卡能力和冲突网段。若系统 `plasma-nm` 升级到非 6.8.4 版本，本软件包启动器会安全回退到系统库，`WiFi-Share` 配置和 dispatcher 仍可独立工作。

### 电源档同步

| 文件 | 用途 |
|---|---|
| `power-profile-sync.py` | 以固件为准补齐桌面状态同步，不恢复缓存偏好或强制设置电池档位。 |
| `mrid6-power-profile-sync.service` | 用户级 systemd 服务单元，软件包安装到 `/usr/lib/systemd/user/` 并启动 `/usr/lib/mrid6-module/power-profile-sync.py`。 |
| `install-power-profile-sync.sh` | 源码模式的用户目录安装器：将运行副本安装到 `~/.local/lib/mrid6-module/`、备份旧文件并更新/启动用户服务。软件包方式由“设置与修复”页迁移旧副本并启用系统用户单元。 |

软件包安装后，在“驯龙高手 → 设置与修复”勾选“电源档同步服务”并点击“安装所选修复”即可启用；它使用 `/usr/lib/systemd/user/mrid6-power-profile-sync.service` 和 `/usr/lib/mrid6-module/power-profile-sync.py`，自动迁移旧副本（备份到 `~/.local/state/mrid6-module/power-sync-migrate-<时间>/`）。如果仍用源码脚本方式，以普通桌面用户运行 `bash ./install-power-profile-sync.sh`；该副本位于 `~/.local/lib/mrid6-module/power-profile-sync.py`，服务单元位于 `~/.config/systemd/user/mrid6-power-profile-sync.service`。
旧版的 `~/.config/mrid6-power-profile-sync/preferred-profile` 文件已停用，可删除；新版不再读取或改写它。
查看状态：

```bash
systemctl --user status mrid6-power-profile-sync.service
journalctl --user -u mrid6-power-profile-sync.service -n 50
```

同步方向：

- 固件快捷键、插拔电源等引起的档位变化，优先由驱动通知 Power Profiles，再更新 KDE。
- 用户通过 KDE 切换时，由 Power Profiles 正常下发固件请求；当前状态以固件回读为准。
- 用户服务每 500ms 观察两侧读数，仅在差异持续稳定 2 秒后，将当前固件档位回填给 Power Profiles。
  它没有“仅更新缓存”的公开接口，因此这一步可能再次写入相同固件档位，同时对齐 CPU 策略；不会切到中间档位或恢复之前的请求。
- 启动、恢复运行或插拔电源时，不再由本服务强制切平衡/性能，也不恢复旧偏好。
- 未识别的固件档位不做猜测；同步失败只记录日志，同一未变化状态不反复尝试。

UPower 应使用系统自带的 `upower.service`，不要长期保留手动运行的 `upowerd --verbose`。若之前调试遗留了手动实例，可用普通桌面用户执行 `python3 -I ./repair-upower.py`：它请求授权、核对总线拥有者的可执行文件，仅结束服务之外的系统 upowerd，再启动正式服务并确认 D-Bus 拥有者与服务 PID 一致。保留软件包提供的权限限制和自动重启；不改写服务文件。

### 手动性能档验证（旧工具）

`apply-and-check.sh` 只用于明确要求的驱动/电源档联合验证。它会卸载/加载内核模块、停止并启动电源管理服务、依次切换性能档，并写入 PowerDevil 设置。**不是安装步骤，不要作为常规恢复命令运行。** 日常安装使用 `install-kernel-module.sh`。

## 维护约定

- 驱动只适用于 MRID6，不要装到其他机型。
- 内核驱动只需匹配当前运行内核；不要把只适用于其他内核的 module 强行塞进当前内核。修复操作只构建当前运行内核，不卸载/重载正在使用的驱动，也不自动重启。
- 不要为了验证而自动切换显卡模式、性能档、风扇/背光设置或重启。
- 网络恢复脚本不会备份或复制热点密码、用户账号和完整防火墙状态；重装后按指南重新授权并保存新热点密码。
- 热点是可选网络功能。仅恢复需要的功能，不要覆盖系统原有的防火墙或网络配置。
