# AirDesk iPadOS Native Shell (`ipad-shell`)

原生 iPadOS 16+ / iOS 16+ AirDesk 副屏壳应用，内置 **USB (`usbmuxd`) 物理直连** + **Apple AWDL 隔空直连（TLS-PSK 端到端加密）** 双通道多路复用隧道库 **`AirDeskTunnelKit`**，专为解决校园网 AP 隔离、Safari 息屏限制与地址栏遮挡而设计。

---

## 核心特性

- **双通道零配置直连（无视校园网 AP 隔离）**
  - **USB 线缆优先（`<1ms`）**：监听本机回环 `127.0.0.1:18725`，插上 USB-C / Lightning 线缆后由 Mac 端 `ios_usb_manager.py` 通过 Apple `usbmuxd` 主动接入并自动无缝升级至 USB 通道。
  - **AWDL 隔空直连（无线自动回退）**：基于 Apple `Network.framework` (`_airdesk._tcp`, `includePeerToPeer = true`) + **TLS 1.2 PSK (`TLS_PSK_WITH_AES_128_GCM_SHA256`, 0x00A8)**，无需路由器同网段即可点对点加密直连；拔掉 USB 线自动无缝回退至 AWDL。
- **本机回环反向代理 (`LocalLoopbackProxy`)**：`WKWebView` 始终加载 `http://127.0.0.1:<localPort>/`，零 ATS 报错、WebSocket 自动同源、`localStorage` 持久化保留。
- **沉浸式副屏体验**：
  - 原生禁用自动锁屏（`UIApplication.shared.isIdleTimerDisabled = true`）。
  - 全面屏纯黑曜石底色 `#07080B`，隐藏状态栏、自动隐藏底部 Home 指示条、禁用回弹与双指缩放。
  - 完整实现 `window.AirDeskNative` JS Bridge（`isNativeApp()`、`getOrientation()`、`setOrientation(mode)`、`getTransportMode()`），与 `android-shell` 保持接口兼容。
- **暗黑毛玻璃配对面板**：自动列出附近 Mac、支持 4–16 位配对码（Keychain 持久化）与相机扫码直连 Mac `/pair` 二维码，并支持三指轻点或长按右上角随时呼出面板。

---

## 3 步编译安装到 iPad

1. **安装 Xcode 15 / 16+**（App Store 免费安装，无需付费开发者账号，普通 Apple ID 即可免费真机签名运行）。
2. **打开工程并选择签名 Team**：
   ```bash
   open ipad-shell/AirDesk.xcodeproj
   ```
   在左侧选择 `AirDesk` 项目 → `TARGETS → AirDesk → Signing & Capabilities`：
   - 勾选 **Automatically manage signing**，选择你的个人 **Apple ID Team**。
   - 若提示 Bundle Identifier 冲突，将 `com.airdesk.ipad` 改为你自己的唯一后缀（例如 `com.yourname.airdesk.ipad`）。
3. **连接 iPad 并运行 (`⌘R`)**：
   - 在顶部设备栏选择你的 iPad，按 `⌘R` 编译安装。
   - 首次在 iPad 上打开时，若系统提示「未受信任的开发者」，前往 iPad「设置 → 通用 → VPN 与设备管理」信任你的 Apple ID，并允许本地网络与相机权限即可。

> 如你安装了 [XcodeGen](https://github.com/yonaskolb/XcodeGen)，也可随时在 `ipad-shell/` 目录运行 `xcodegen generate` 基于 `project.yml` 重新生成工程文件。

---

## 运行 `AirDeskTunnelKit` 本地测试（无需安装 Xcode）

`AirDeskTunnelKit` 是纯 SwiftPM 核心隧道库，支持在 macOS 上直接执行全量单元测试与实机 TLS-PSK / 回环代理 / USB 故障切换集成测试：

```bash
cd ipad-shell/AirDeskTunnelKit
swift test
```

测试覆盖：
1. 9 字节大端 `MuxProtocol` 编解码、逐字节分片重组、非法帧类型与 `>1 MiB` 越界拒绝、并发多流、64KB 自动分片、`PING`/`PONG` 心跳与 `OPEN_ERR`。
2. **实机 TLS 1.2 PSK (`0x00A8`) 握手**：正确 PIN 握手成功并传输多路复用帧，错误 PIN 被 TLS 层拒绝。
3. **`LocalLoopbackProxy` 端到端转发**：真实 `URLSession` 并发 HTTP 请求 + 持久化全双工 WebSocket 风格双向帧转发。
4. **USB 优先升级与拔线自动故障回退 AWDL**。
5. **实机 Bonjour `_airdesk._tcp` 服务发现（含 TXT 元数据解析）与 TLS-PSK 拨号**。
6. **AirDesk `/pair` 二维码解析器**（Bonjour `.local` URL、LAN IP URL、裸 4–16 位 PIN、`airdesk://` 协议与非法输入校验）。
