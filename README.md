<div align="center">

# AirDesk

**让吃灰旧平板变身零延迟、高颜值的 Windows / macOS 桌面伴侣屏**

流体双语歌词 · 400 粒子随风切歌 · AI 编程助手灵动岛 & 系统通知 · 一键切耳机/音箱 · USB / AWDL 直连

**简体中文** · [English](README_EN.md)

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Host-Windows%2010%2F11%20%7C%20macOS%2013%2B-0078D6)](#compatibility)
[![Client](https://img.shields.io/badge/Client-Android%208.0%2B%20%7C%20HarmonyOS%20%7C%20iPadOS-3DDC84)](#compatibility)
[![Latency](https://img.shields.io/badge/USB%20Latency-%3C%202ms-5fd4a1)](#why-airdesk)
[![Native Shells](https://img.shields.io/badge/Native%20Shell-66KB%20APK%20%7C%20iPadOS%20Shell-orange)](#security)
[![Live Demo](https://img.shields.io/badge/Live%20Demo-%E5%8E%9F%E7%89%88%E5%89%8D%E7%AB%AF%E5%9C%A8%E7%BA%BF%E4%BD%93%E9%AA%8C-8a63f6)](https://1105355879zzy.github.io/AirDesk/)

[效果与动效](#-demo) · [快速上手](#-quick-start) · [macOS 快速上手](#macos-quick-start) · [核心亮点](#-features) · [设备兼容与校园网](#compatibility) · [macOS 平台说明](#macos-notes) · [隐私与安全](#security) · [在线交互体验](https://1105355879zzy.github.io/AirDesk/)

<br/>

<img src="docs/screenshots/hero_showcase.png" alt="AirDesk 主视觉：3:2 横屏流体歌词 + 实机原生竖屏" width="96%" />

</div>

---

<a id="why-airdesk"></a>
## 为什么做 AirDesk？

不想让桌角吃灰的旧平板继续接灰，但试了一圈传统的「虚拟副屏推流方案」后发现三个痛点：**持续硬解视频流导致平板发烫掉电、画质压缩不够通透、只给一块空屏还得自己天天拖窗口**。

于是有了 **AirDesk**——不装虚拟显卡驱动、不推视频流，仅靠一根普通 USB 数据线（Android `adb reverse` / iPad `usbmuxd`）或点对点加密直连（Apple AWDL TLS-PSK）每秒同步几 KB 状态数据，全部字体、毛玻璃、流体光晕与粒子动效都在平板端**原生满血分辨率渲染**：

| 对比维度 | 传统投屏 / 虚拟副屏方案 | AirDesk（原生伴侣屏） |
| :--- | :--- | :--- |
| **延迟与清晰度** | 视频流编码传输，偶发掉帧或字体发虚 | **原生像素级清晰度**，USB 本地回环延迟 `< 2ms` |
| **发热与续航** | 长时间解码视频流，平板温热甚至越充越掉电 | **冰凉省电** + Android 内置「纯 USB 省电模式」（暂停 Wi-Fi/蓝牙、降 60Hz，退出逐项无损恢复） |
| **桌搭美学** | 干巴巴的空扩展屏，需要自己折腾小组件 | 放歌自动切入 **流体双语歌词**，停播优雅回归 **StandBy 极简大时钟** |
| **AI 编程联动** | 需要反复切窗口盯终端 / IDE 进度 | 顶部 **AI 灵动岛 + 原生系统通知**自动监听进度，**等待确认 / 跑完任务时呼吸光与通知双提醒** |
| **免安装先体验** | 必须先装完驱动和客户端才能看效果 | 提供 **100% 原版成品前端在线体验**（仅 ~500KB，开 GitHub Pages 即点即玩，非简化小样！） |

---

<a id="-demo"></a>
## ✨ 界面与动效演示

### 独立切歌动效特写：400 粒子随风飘散 · 整屏流体换色（双方向无缝循环）

> 30fps 逐帧零丢帧实录（24 位真彩直显，零 GIF 噪点）；如需观看完整 `1860×1224` 超清 MP4（仅 2.47MB），请点击查看 [`docs/screenshots/airdesk_cover_wind.mp4`](docs/screenshots/airdesk_cover_wind.mp4)。  
> 💡 **想亲自点切歌、滑封面体验原版 400 粒子与 AI 灵动岛？** 直接访问在线体验页 `https://1105355879zzy.github.io/AirDesk/`（**100% 真实成品前端直出**，仅约 500 KB，无后端依赖，开启 GitHub Pages 即可用）。

<div align="center">
  <img src="docs/screenshots/airdesk_cover_wind.webp" alt="AirDesk 400 粒子随风飘散切歌与整屏流体换色独立特写" width="88%" />
</div>

<br/>

### 招牌动效定格 · AI 灵动岛三态闭环 · 桌搭效率四件套

<div align="center">
  <img src="docs/screenshots/feature_particle_transition.png" alt="400 粒子随风飘散切歌与封面实时取色流体光" width="96%" />
  <br/><br/>
  <img src="docs/screenshots/feature_ai_island.png" alt="AI 编程助手灵动岛三态闭环：执行中、琥珀光等待确认、翡翠绿完成轻结果卡" width="96%" />
  <br/><br/>
  <img src="docs/screenshots/feature_desk_essentials.png" alt="桌搭效率四件套：一键切耳机音箱、底部快捷胶囊、待机大时钟与 66KB 原生壳" width="96%" />
</div>

---

<a id="-quick-start"></a>
## 🚀 Windows 3 分钟快速上手

### 方式 A：小白免环境绿色版（最推荐，不用装 Python 和 Node.js）
1. 前往 **[Releases · v1.0.0](https://github.com/1105355879zzy/AirDesk/releases/tag/v1.0.0)** 下载 **`AirDesk-v1.0.0-win64-standalone.zip`** 并解压；
2. 直接双击 **`AirDesk.exe`**（首次如遇 Windows 未签名蓝框提醒，点「更多信息 → 仍要运行」），程序会静默常驻在右下角系统托盘并自动配置 `adb`；
3. 电脑浏览器打开 `http://127.0.0.1:18720` 可立即预览（平板连线见下方第 2–3 步）。

> 想要超轻量包（仅 ~850KB，需本机有 Python 3.11+、免 Node.js）？也可在同一 Release 页下载 **`AirDesk-v1.0.0-windows.zip`**，解压双击 `start_airdesk.bat`。

### 方式 B：从源码运行（开发者）
- **环境前提**：Windows 10 / 11 · **Python 3.11+**（有 `uv` 自动优先）· **Node.js 20+**（有 `pnpm` 自动优先）

```bash
git clone https://github.com/1105355879zzy/AirDesk.git
cd AirDesk
```
直接双击根目录下的 **`start_airdesk.bat`**，首次会自动创建 `backend\.venv`、安装依赖、构建前端并拉起右下角系统托盘。

### 第 2 步：在平板上开启 USB 调试（仅首次）
1. 打开平板 **设置 → 关于平板**，连续点击版本号 7 次开启「开发者模式」。
2. 进入 **开发人员选项**，打开 **USB 调试**（部分机型建议顺手打开「仅充电模式下允许 ADB 调试」）。
3. 用**支持数据传输的 USB 线**连接电脑，弹窗时勾选 **「始终允许」** 并确定。

### 第 3 步：一键安装 66KB 平板全屏外壳（或直接用浏览器）
- 右键 Windows 托盘 **AirDesk 图标** → 点击 **「在平板打开 AirDesk App」**，首次会自动通过 USB 安装 66KB 原生沉浸全屏壳并拉起；
- 如不想安装任何 APK，也可在托盘点 **「在平板浏览器打开」**，再通过浏览器菜单「添加到桌面」全屏使用。

---

<a id="macos-quick-start"></a>
## 🍎 macOS 快速上手

- **环境前提**：macOS 13+（Apple Silicon / Intel）· **Xcode Command Line Tools**（`xcode-select --install`，含 Swift 6+ 工具链）· **Python 3.11+** · **Node.js 20+**（`pnpm` / `npm`）

### 方式 A：构建并安装原生 `/Applications/AirDesk.app`（推荐）

```bash
python3 scripts/build_macos_app.py --dmg --install
```

一键完成原生 Swift 菜单栏宿主、AWDL 加密桥接二进制与前端构建，同时输出可拖拽安装的 **`dist/AirDesk-macOS.dmg`** 并原子安装 **`/Applications/AirDesk.app`**：
- **纯原生体验**：支持 **Spotlight（`⌘Space` → AirDesk）** 与应用程序启动，**零 Terminal 黑框**，以 `LSUIElement` 静默常驻右上角菜单栏（支持开机自启）。
- **原生通知与独立内置盘运行环境**：内置 **`UNUserNotificationCenter`** 原生 Agent 任务系统通知；Python 运行时与缓存/PIN 独立部署在内置盘 **`~/Library/Application Support/AirDesk`**（日志位于 `~/Library/Logs/AirDesk/airdesk.log`），启动后彻底脱离源码仓库或外接硬盘依赖。
- **一键连接 iPad / 平板**：点击右上角 AirDesk 菜单栏图标即可呼出 `/pair` 配对二维码、复制访问地址、切换校园网隐身模式或开启 Agent 系统通知。

### 方式 B：从源码运行（开发者）
- **图形化快捷启动**：在访达中直接双击根目录的 **`start_airdesk.command`**，首次会自动创建 `backend/.venv`、构建前端并拉起顶部菜单栏（`scripts/tray_macos.py`）。
- **命令行无头启动**：
  ```bash
  backend/.venv/bin/python scripts/launch_airdesk.py --lan
  ```
  > 提示：iPad / 局域网模式无需 `adb`；如需在 macOS 上同时通过 USB 连接 Android / 鸿蒙平板，可追加 `--adb` 参数自动配置 Android Platform-Tools。

---

<a id="-features"></a>
## 🎯 核心亮点一览

- **「轻」美学流体歌词 & 封面手势**：Windows 直读全局 SMTC（网易云、QQ 音乐、Spotify、Apple Music、浏览器通吃），macOS 通过官方 AppleScript/JXA 接入 Apple Music / Spotify / VLC；`30px` 无框封面 + 10 秒潮汐光晕 + **1.4 秒 400 粒子随风飘散切歌** + L1 光影微放大双语歌词；封面区支持**左右滑切歌、双击红心、单击暂停/播放**与纯净专注模式。
- **AI 编程助手灵动岛**：零侵入纯本地只读监听 **Antigravity**、**Codex**、**Claude Code**（多助手叠层轮播）；展开看 4 站阶段轨道与最近足迹；**等待确认（琥珀光）**或**任务完成（翡翠绿轻结果卡 + 改动文件清单 + 一键归档）**时边缘呼吸光提醒。
- **Agent 任务系统通知（多端协同）**：
  - **macOS 菜单栏开关**：原生 `AirDesk.app` 与 `tray_macos.py` 均提供 **「Agent 任务系统通知」** 开关，基于原生 `UNUserNotificationCenter` 推送任务完成、等待确认与异常提醒；
  - **iPadOS 原生通知**：原生壳内置 `UNUserNotificationCenter` 提醒，支持通知栏内联 **「已查看 / 归档」** 操作一键确认；
  - **前端 Dock 3 档切换**：底部快捷控制栏支持在 **`系统通知`** / **`通知 + 灵动岛`** / **`仅灵动岛`** 三种模式间一键切换，按专注程度自由组合。
- **桌搭高频细节**：悬浮音量胶囊内藏 **一键切耳机 ⇄ 音箱**（Windows 原生 COM `IPolicyConfig` / macOS 原生 `CoreAudio`）；硬件监测支持「常驻 / 高负载自动浮现 / 隐藏」三态（Windows NVIDIA GPU + macOS Apple Silicon / Intel GPU）；待机大时钟带电脑端缓存天气（平板零流量）、**昼夜微光自适应**、夜间护眼与 **纯本地「今日足迹」极简夜卡**（统计听歌数/时长、单曲循环之最、AI 完工数与专注时长，支持一键保存 `1080×1350` 高清分享图）；断线 5 秒优雅滑回本地时钟。
- **零依赖原生外壳 & 可选纯 USB 省电**：Android 端提供 66KB 零依赖原生 WebView 壳（防息屏、无地址栏、四向重力感应），USB 绑定专属副屏序列号并支持 **5 项独立省电开关**（Wi-Fi / 蓝牙 / 60Hz / 勿扰 / 后台同步）热恢复；iPadOS 端提供原生 `WKWebView` 双通道壳（AWDL 无线加密直连 + `usbmuxd` USB 有线热升级）。

---

<a id="compatibility"></a>
## 📱 设备兼容性与校园网指南

| 设备类型 | 连接方式 | 兼容状态 | 说明 |
| :--- | :--- | :---: | :--- |
| **Android & HarmonyOS 2 / 3 / 4 平板**（Android 8.0+） | USB 有线 + 66KB 原生 App | **完整支持** | 主力实机调校于华为 MatePad Air 11.5"（3:2，HarmonyOS 4.2），支持完整 USB `adb reverse` 与 APK 安装；个别 ROM 锁 60Hz 键值不同会自动安全跳过 |
| **HarmonyOS NEXT 5.0+ 平板** | 局域网 Wi-Fi 浏览器 PWA | **网页 PWA 可用** | HarmonyOS NEXT 5.0+ 不再兼容 Android APK 与常规 ADB 调试，可通过局域网 + 4 位配对码在浏览器全屏使用 |
| **Android 手机**（Android 8.0+） | USB 有线 / 局域网 | **自适应可用** | 独立隔离 `<540px` 窄竖屏单列与 `<430px` 矮横屏模式，避让边缘返回手势 |
| **iPadOS（Safari PWA）** | 局域网 / Bonjour `.local` / USB 互联网共享 | **开箱即用** | 扫描 Mac `/pair` 二维码自动填入 PIN，添加到主屏幕即可使用（需在系统设置中关闭自动锁屏） |
| **iPadOS（原生壳 `ipad-shell/`）** | 无线 AWDL TLS-PSK + 有线 `usbmuxd` USB | **双通道原生支持** | 防息屏全屏 `WKWebView` + 无视校园网 AP 隔离 + 原生 Agent 通知；需本机 Xcode 签名安装 |

### iPadOS 与校园网连接方案

1. **Safari PWA（零编译，开箱即用）**：
   - 点击 Mac 菜单栏 **「显示 iPad 配对二维码」**（或访问 `http://127.0.0.1:18720/pair`），iPad 相机**一次扫码自动携带 4 位 PIN 登录**，默认优先通过 Bonjour 地址 **`http://<Mac>.local:18720`** 访问。
   - **校园网 AP 隔离（同 Wi-Fi 无法互访）**：用 USB-C / Lightning 线把 iPad 接到 Mac，在 macOS **系统设置 → 通用 → 共享 → 互联网共享**中开启「通过 **iPad USB** 共享」；`/pair` 会自动识别 **`bridge100`** 网桥地址，绕过校园网 AP 隔离直接连通。
2. **iPadOS 原生壳（[`ipad-shell/`](ipad-shell/)，推荐重度用户）**：
   - **全屏防息屏体验**：基于原生 `WKWebView`（禁用自动锁屏、纯黑曜石底色、隐藏状态栏与 Home 指示条、兼容 `window.AirDeskNative`）。
   - **无线 AWDL + 有线 USB 自动无感升级**：无线通过 Apple **AWDL 点对点 TLS-PSK 加密隧道**（`_airdesk._tcp`）隔空直连，无需路由器同网段；插上数据线后由 Mac 端 `ios_usb_manager.py` 通过 Apple **`usbmuxd`** 自动接管并热升级至 **USB 直连（`:18725`）**，拔线无缝回退 AWDL。
   - **校园网隐身模式（Campus Stealth Mode）**：在 Mac 菜单栏关闭「允许局域网 / Safari 网页访问 (`0.0.0.0`)」后，后端仅绑定 `127.0.0.1` 不向校园网暴露端口，原生 iPad 壳仍可通过 AWDL 或 USB 加密通道正常工作。
   - **原生 Agent 通知**：基于 `UNUserNotificationCenter`，支持在通知栏直接点击 **「已查看 / 归档」** 完成内联确认。
   - **构建透明说明**：核心隧道库 **`AirDeskTunnelKit`** 已接入 macOS SwiftPM CI 自动测试；iPadOS App 工程 **`ipad-shell/AirDesk.xcodeproj`** 需要在本机 **Xcode** 中使用个人免费 Apple ID 签名并安装至实机 iPad（详细步骤见 [`ipad-shell/README.md`](ipad-shell/README.md)）。

> 欢迎在 [Issues · 设备兼容反馈](.github/ISSUE_TEMPLATE/device_compatibility.md) 提交你的实测机型！

---

<a id="macos-notes"></a>
## 💻 macOS 平台能力与透明说明

为了保证零侵入、免 `sudo` 且完全遵守 macOS 系统安全边界，macOS 端采用以下原生实现方案：

- **GPU 监控（Apple Silicon / Intel）**：通过**免 `sudo`** 的 `/usr/sbin/ioreg` 查询 `IOAccelerator` 性能统计，无需管理员权限或 `powermetrics`，即可获取 Apple Silicon（M1–M4 统一内存）与 Intel Mac 的 GPU 型号、利用率与显存/统一内存占用。
- **音频输出切换与音量同步**：通过 Python `ctypes` 直接调用 macOS 原生 **`CoreAudio`** 框架实现耳机 ⇄ 音箱一键切换、虚拟设备过滤与主音量/静音同步，零外部命令行工具依赖。
- **媒体信息与播放控制**：通过官方自动化接口 **AppleScript / JXA** 接入 **Apple Music、Spotify、VLC**。
  - **透明说明**：**macOS 15.4+ 已对私有 `MediaRemote.framework` 施加严格 entitlement 限制**，AirDesk 明确不采用绕过系统权限检查的私有 Hook；
  - Windows 端的 `netease_probe.py` 为 **Windows 独占模块**；在 macOS 端，双语歌词匹配与 `800×800` 高清封面补全统一通过公开接口完成。

---

<a id="security"></a>
## 🔒 隐私、安全与透明说明

1. **纯本地架构，零遥测上传**：所有媒体状态、AI 会话摘要与硬件数据均仅在你的本机回环（`127.0.0.1`）、受配对码保护的局域网或 **AWDL TLS 1.2 PSK 端到端加密隧道**内传输，不向任何第三方服务器上传隐私数据（仅按需从公开接口拉取歌词、封面与本机天气）。
2. **关于 66KB `AirDesk.apk` 的校验与权限**：
   - **文件大小**：`66,343 bytes`（v1.1.0）
   - **SHA256**：`EB5E86184C672EDC89BF08C405CB7CC4F1C52CC4545CA764C42B39AEAE354EBE`
   - **声明权限**：仅 `android.permission.INTERNET` **1 项权限**（`allowBackup="false"`，无存储/定位/通讯录/后台常驻权限）
   - 全部 Java 源码与无 Gradle 构建脚本均在 [`android-shell/`](android-shell/) 目录完全透明，可随时自行签名重建。
3. **关于网易云音乐高清封面/红心增强探针（`netease_probe.py`，仅 Windows）**：
   - 为弥补 Windows SMTC 不提供网易云歌曲 ID 与红心状态的局限，`netease_probe.py` 仅对本机网易云进程执行**只读读取**（仅提取当前歌曲 ID 与播放进度用于获取 800×800 高清封面与精准双语歌词），**零内存写入、零账号读取、零数据外发**；如个别安全软件提示只读进程访问，属于正常启发式提醒，亦可随时切回任意其他播放器仅走 Windows 原生 SMTC。
4. **局域网 4 位配对码防爆破与校园网隐身护栏**：
   - 本机浏览器、Android USB `adb reverse` 与 iPad USB `usbmuxd` 均走本机回环；
   - 非回环局域网客户端必须提供 4 位配对码（源码模式持久化保存于 `backend/.cache/lan_pin.txt`，macOS 原生 `.app` 保存于 `~/Library/Application Support/AirDesk/lan_pin.txt`，权限 `0600`，也可通过 `AIRDESK_LAN_PIN` 自定义），**连续输错 5 次自动触发 60 秒冷却锁定（HTTP 429 / WS 4429）**，同时强制校验 WebSocket `Origin`；
   - 在校园网等公共 Wi-Fi 下可关闭 `0.0.0.0` 监听开启**校园网隐身模式**，仅保留 AWDL TLS-PSK / USB 直连。

---

## ⚙️ 进阶配置与常见问题

<details>
<summary><b>🤖 AI 编程助手接入（含可选 Claude Code 毫秒级 Hook 与自定义 API）</b></summary>

AirDesk 默认**零配置自动只读监听**以下本地目录：
- **Antigravity**：`~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl`
- **Codex**：`~/.codex/sessions/**/rollout-*.jsonl`（支持 `exec_command` / `shell_command` / `update_plan` / `apply_patch`）
- **Claude Code**：`~/.claude/projects/**/*.jsonl`（支持 `TodoWrite` / `Read` / `Edit` / `Bash` / `AskUserQuestion`）

**可选：为 Claude Code 开启毫秒级精确通知（Hook）**  
在 `~/.claude/settings.json` 中加入（将 `<AirDesk目录>` 替换为本机实际路径，macOS 可用 `python3`）：
```json
{
  "hooks": {
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "python <AirDesk目录>/scripts/claude_hook.py UserPromptSubmit" }] }],
    "PreToolUse": [{ "hooks": [{ "type": "command", "command": "python <AirDesk目录>/scripts/claude_hook.py PreToolUse" }] }],
    "Notification": [{ "hooks": [{ "type": "command", "command": "python <AirDesk目录>/scripts/claude_hook.py Notification" }] }],
    "Stop": [{ "hooks": [{ "type": "command", "command": "python <AirDesk目录>/scripts/claude_hook.py Stop" }] }]
  }
}
```

**自定义脚本推送接口**（`POST http://127.0.0.1:18720/api/ai-event`）：
```json
{
  "id": "my-script:01",
  "provider": "custom",
  "label": "本地训练",
  "status": "completed",
  "summary": "模型微调完成 (loss 0.142)",
  "needsAttention": true
}
```
</details>

<details>
<summary><b>🔧 可选环境变量一览</b></summary>

| 变量名 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `AIRDESK_PORT` | `18720` | 服务监听端口 |
| `AIRDESK_HOST` | `127.0.0.1` | 监听地址（给 iPad 局域网 Safari 使用时可设为 `0.0.0.0`） |
| `AIRDESK_LAN_PIN` | 自动生成 4 位码 | 自定义局域网 / AWDL 配对码（4–16 位） |
| `AIRDESK_TABLET_ECO` | `1` | 设为 `0` 启动时默认关闭纯 USB 省电模式 |
| `AIRDESK_WEATHER_CITY` | 自动定位 | 手动指定天气城市（如 `Shanghai`） |
| `AIRDESK_WEATHER_COORDS` | 自动定位 | 手动指定经纬度（如 `31.23,121.47`） |
| `AIRDESK_DEVICE_SERIAL` | 自动绑定 | 手动指定绑定的 Android USB 设备序列号 |
| `AIRDESK_DATA_DIR` | `backend/.cache` | 自定义可写数据与缓存目录（macOS 原生 `.app` 默认设为 `~/Library/Application Support/AirDesk`） |
| `AIRDESK_DISABLE_NATIVE_BRIDGE` | `0` | 设为 `1` 禁用 macOS AWDL / iPad `usbmuxd` 原生桥接守护进程（CI 与纯本机调试用） |
</details>

<details>
<summary><b>❓ 常见问题（连不上 / 断电恢复 / 自行重编 APK）</b></summary>

- **平板插上线没反应？** 确认使用支持数据传输的 USB 线（非纯充电线），开启 USB 调试并允许 RSA 授权；右键托盘 / 点击菜单栏 → **查看日志**可查详情。
- **突然拔线或电脑断电，Android 平板 Wi-Fi/蓝牙怎么恢复？** 省电前会自动持久化原设置；重新插上数据线并双击 **`restore_tablet.bat`**（Windows）或 **`restore_tablet.command`**（macOS），或在托盘点「立即恢复平板设置」即可逐项无损还原。
- **如何自己重新编译 `AirDesk.apk`？** 配置好 JDK、Pillow 与 `ANDROID_HOME`（Android SDK 34），设置 `AIRDESK_KEYSTORE_PASS` 后运行 `python android-shell/build_apk.py` 即可生成并校验签名。
</details>

---

## 🧭 设计边界（不做清单 / Non-Goals）与已验证机型

为了守住 AirDesk 的「轻」与安静桌面器物感，以下方向**明确不做**：
- **不做聊天 / 邮件 / 系统全量通知转发**：避免把安静的伴侣屏变成制造焦虑的弹窗屏（仅提供专注的 AI 编程 Agent 任务状态提醒，且可随时切换为纯灵动岛）。
- **不做通用小组件商店 / 自由拖拽看板**：宁可把一套布局雕琢到像素级耐看，也不做成臃肿杂货铺。
- **不做视频流投屏 / 虚拟显卡扩展屏**：已有成熟串流工具负责该场景，AirDesk 专注零解码发烫的原生渲染伴侣屏。

> **已验证机型**：Windows + Android 端主力实机验证于 **华为 MatePad Air 11.5" (2023 / HarmonyOS 4.2)**；macOS 端已实机验证于 **Apple Silicon Mac（原生 `/Applications/AirDesk.app` + AWDL + M4 GPU + CoreAudio）**；欢迎实测其他机型后通过 [设备兼容反馈模板](.github/ISSUE_TEMPLATE/device_compatibility.md) 提交报告。

---

## 🏗️ 项目结构与开发测试命令

```text
airdesk/
├── .github/workflows/ci.yml  # 双平台 GitHub Actions CI（Win/macOS pytest、前端构建、Swift 测试与编译）
├── backend/                  # FastAPI + WebSocket 服务端（Windows / macOS 双平台）
│   ├── pairing.py            # 纯 Python QR 码生成、局域网/Bonjour/bridge100 发现与 /pair 配对页
│   ├── app_paths.py          # 运行目录解耦（源码模式 vs macOS ~/Library/Application Support/AirDesk）
│   ├── awdl_manager.py       # macOS AWDL TLS-PSK 桥接进程生命周期管理
│   ├── ios_usb_manager.py    # Apple usbmuxd iPad USB 物理直连隧道管理
│   ├── collectors/           # Windows SMTC/网易云探针、macOS JXA 媒体/CoreAudio/ioreg GPU、双语歌词、AI 监听、天气与今日足迹
│   ├── native/macos/         # 原生 Swift 包：AirDeskBridge (AWDL TLS-PSK) & AirDeskMacApp (菜单栏宿主)
│   ├── tests/                # 185+ 项跨平台后端自动化回归测试
│   └── requirements.txt      # 双平台条件依赖（开发测试见 requirements-dev.txt）
├── frontend/                 # React 19 + TypeScript + Vite + Tailwind CSS v4 流体界面
├── android-shell/            # 零依赖 66KB 原生 Android WebView 沉浸全屏外壳与构建脚本
├── ipad-shell/               # iPadOS 原生壳：AirDeskTunnelKit (SwiftPM) + AirDesk.xcodeproj
├── scripts/                  # build_macos_app.py 打包器、tray_macos.py / tray_airdesk.py、launch_airdesk.py 与 claude_hook.py
├── docs/                     # 100% 原版前端 GitHub Pages 在线演示包 (~502KB) 与高清宣传素材 (screenshots/)
├── start_airdesk.bat         # Windows 一键初始化与无黑框托盘启动器
├── restore_tablet.bat        # Windows 一键恢复平板省电设置工具
├── start_airdesk.command     # macOS 源码一键初始化与菜单栏启动器
└── restore_tablet.command    # macOS 一键恢复平板省电设置工具
```

```bash
# 1. 后端自动化测试（185+ 项；Windows 请用 .\backend\.venv\Scripts\python.exe）
backend/.venv/bin/python -m pip install -r backend/requirements-dev.txt
AIRDESK_DISABLE_NATIVE_BRIDGE=1 backend/.venv/bin/python -m pytest backend/tests -v

# 2. macOS / iPadOS 原生 Swift 测试（3 个 SwiftPM 包）
(cd backend/native/macos/AirDeskBridge && swift test)
(cd backend/native/macos/AirDeskMacApp && swift test)
(cd ipad-shell/AirDeskTunnelKit && swift test)

# 3. 前端类型检查与生产构建
cd frontend && pnpm typecheck && pnpm build
```

---

## 📄 开源协议与社区

本项目基于 **[GNU General Public License v3.0 (GPL-3.0)](LICENSE)** 协议开源，源自上游项目 **[1105355879zzy/AirDesk](https://github.com/1105355879zzy/AirDesk)**。  
你可以自由免费使用、学习与修改；如果你修改并二次分发本项目或其衍生版本，请遵循 GPL-3.0 协议同样保持开源并保留原作者署名。

感谢 **[1105355879zzy/AirDesk](https://github.com/1105355879zzy/AirDesk)** 原作者及 **[LINUX DO](https://linux.do)** 社区的开源氛围与交流分享，欢迎各位佬友试用、提 Issue 或 PR！

---

<div align="center">
  如果 <b>AirDesk</b> 让你的吃灰旧平板重新亮了起来，欢迎点一颗右上角的 ⭐ <b>Star</b> 支持一下！
</div>
