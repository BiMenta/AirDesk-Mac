<div align="center">

# AirDesk

**Turn your dusty old tablet into a zero-latency, aesthetic Windows & macOS desk companion display**

Fluid Bilingual Lyrics · 400-Shard Wind Cover Transition · AI Coding Dynamic Island & Native Alerts · 1-Click Audio Output Switch · USB / AWDL Direct Link

[简体中文](README.md) · **English**

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Host-Windows%2010%2F11%20%7C%20macOS%2013%2B-0078D6)](#compatibility)
[![Client](https://img.shields.io/badge/Client-Android%208.0%2B%20%7C%20HarmonyOS%20%7C%20iPadOS-3DDC84)](#compatibility)
[![Latency](https://img.shields.io/badge/USB%20Latency-%3C%202ms-5fd4a1)](#why-airdesk)
[![Native Shells](https://img.shields.io/badge/Native%20Shell-66KB%20APK%20%7C%20iPadOS%20Shell-orange)](#security)
[![Live Demo](https://img.shields.io/badge/Live%20Demo-Try%20Full%20Frontend%20Online-8a63f6)](https://1105355879zzy.github.io/AirDesk/)

[Demo & Motion](#demo) · [Windows Quick Start](#quick-start) · [macOS Quick Start](#macos-quick-start) · [Highlights](#highlights) · [Compatibility](#compatibility) · [macOS Notes](#macos-notes) · [Privacy & Security](#security) · [Live Online Demo](https://1105355879zzy.github.io/AirDesk/)

<br/>

<img src="docs/screenshots/hero_showcase.png" alt="AirDesk Hero Showcase: 3:2 Landscape Fluid Lyrics + Native Portrait Tablet" width="96%" />

</div>

---

<a id="why-airdesk"></a>
## Why AirDesk?

Traditional virtual-display streaming apps continuously encode/decode high-res video streams — making old tablets run hot, draining battery, compressing fonts, and leaving you with an empty desktop you still have to drag windows onto.

**AirDesk takes a completely different approach:** zero video streaming, zero virtual display drivers, near-zero GPU/CPU overhead. Over a standard USB cable (Android `adb reverse` / iPad `usbmuxd`) or peer-to-peer encrypted tunnel (Apple AWDL TLS-PSK), it syncs just a few KB/s of state while your tablet renders every font, frosted glass card, ambient glow, and particle transition **natively at full display sharpness**.

| Comparison | Traditional Video-Streaming Secondary Displays | AirDesk (Native Companion Display) |
| :--- | :--- | :--- |
| **Latency & Sharpness** | Video compression artifacts & occasional frame drops | **Native pixel-sharp rendering**, `< 2ms` USB loopback |
| **Thermals & Power** | Warm tablet & battery drain under constant video decode | **Runs ice-cool** + Android Pure USB Eco Mode (pauses Wi-Fi/BT, drops to 60Hz, auto-restores on exit) |
| **Desk Aesthetics** | Blank screen requiring manual window management | Auto-switches between **Fluid Lyrics** & **Minimalist StandBy Clock** |
| **AI Coding Companion** | Constantly alt-tabbing to check CLI/IDE agent status | **Dynamic Island + Native Notifications** monitor **Antigravity / Codex / Claude Code** with edge glow & OS alerts |
| **Try Before Installing** | Must install drivers & apps first | **[100% Real Frontend Live Demo](https://1105355879zzy.github.io/AirDesk/)** (~502 KB, runs directly in your browser) |

---

<a id="demo"></a>
## ✨ Demo & Motion

### Track-Switch Showcase: 400-Shard Wind Dispersal & Fluid Color Morph

> Captured frame-by-frame at 30fps (TrueColor WebP, zero GIF dithering). Full `1860×1224` HD MP4: [`docs/screenshots/airdesk_cover_wind.mp4`](docs/screenshots/airdesk_cover_wind.mp4).  
> 💡 **Want to swipe covers and try the real animations yourself?** Open the **[Live Online Demo](https://1105355879zzy.github.io/AirDesk/)** (exact production frontend, no installation needed).

<div align="center">
  <img src="docs/screenshots/airdesk_cover_wind.webp" alt="400-Shard Wind Dispersal and Fluid Ambient Color Morph" width="88%" />
</div>

<br/>

<div align="center">
  <img src="docs/screenshots/feature_particle_transition.png" alt="400-Shard Wind Dispersal Freeze Frame" width="96%" />
  <br/><br/>
  <img src="docs/screenshots/feature_ai_island.png" alt="AI Coding Dynamic Island: Working, Amber Waiting Alert, Emerald Completed Result Card" width="96%" />
  <br/><br/>
  <img src="docs/screenshots/feature_desk_essentials.png" alt="Desk Essentials: 1-Click Audio Output Switch, Quick Dock, StandBy Clock, 66KB Native Shell" width="96%" />
</div>

---

<a id="quick-start"></a>
## 🚀 Windows Quick Start (3 Minutes)

### Option A: Zero-Dependency Portable Build (Recommended — No Python or Node.js Required)
1. Download **`AirDesk-v1.0.0-win64-standalone.zip`** from **[Releases · v1.0.0](https://github.com/1105355879zzy/AirDesk/releases/tag/v1.0.0)** and unzip it.
2. Double-click **`AirDesk.exe`** *(since this is an unsigned indie open-source binary, click "More info → Run anyway" if Windows SmartScreen prompts)* — AirDesk quietly docks into your Windows system tray and auto-configures `adb`.
3. Preview immediately at `http://127.0.0.1:18720` in your PC browser, or plug in your tablet below.

> Prefer a super-lightweight (~850 KB) prebuilt-frontend package (requires Python 3.11+, no Node.js)? Grab **`AirDesk-v1.0.0-windows.zip`** from the same release and double-click `start_airdesk.bat`.

### Option B: Run from Source (Developers)
- **Requirements**: Windows 10/11 · **Python 3.11+** (`uv` auto-detected if installed) · **Node.js 20+** (`pnpm` auto-detected if installed)

```bash
git clone https://github.com/1105355879zzy/AirDesk.git
cd AirDesk
```
Double-click **`start_airdesk.bat`** — first launch automatically creates `backend/.venv`, installs dependencies, builds the frontend, and starts the system tray app.

### Connect Your Android / HarmonyOS Tablet (One-Time Setup)
1. On your Android / HarmonyOS 2–4 tablet, enable **Developer Options → USB Debugging** and plug it into your PC with a **data-capable USB cable** (approve the RSA prompt with *Always allow*).
2. Right-click the **AirDesk tray icon** → **Open on Tablet (AirDesk App)** — it automatically installs the **66 KB native fullscreen WebView shell** via USB and launches it!
3. *(Prefer no APK?)* Choose **Open in Tablet Browser** instead and use "Add to Home Screen".

---

<a id="macos-quick-start"></a>
## 🍎 macOS Quick Start

- **Requirements**: macOS 13+ (Apple Silicon / Intel) · **Xcode Command Line Tools** (`xcode-select --install`, Swift 6+ toolchain) · **Python 3.11+** · **Node.js 20+** (`pnpm` or `npm`)

### Option A: Build & Install Native `/Applications/AirDesk.app` (Recommended)

```bash
python3 scripts/build_macos_app.py --dmg --install
```

Builds and signs the native Swift menu bar host, bundles the AWDL TLS-PSK bridge binary and production frontend, creates a draggable **`dist/AirDesk-macOS.dmg`**, and atomically installs **`/Applications/AirDesk.app`**:
- **True Native macOS App**: Launch from **Spotlight (`⌘Space` → AirDesk)** or `/Applications` with **zero Terminal window**, living cleanly in the menu bar (`LSUIElement`) with optional LaunchAgent auto-start.
- **Native Notifications & Internal-Disk Runtime**: Delivers Agent alerts via native **`UNUserNotificationCenter`**; provisions an isolated Python runtime, PIN, and cache on your internal disk at **`~/Library/Application Support/AirDesk`** (logs at `~/Library/Logs/AirDesk/airdesk.log`), with zero runtime dependency on external drives or the source directory.
- **One-Click iPad Pairing**: Open the AirDesk menu bar icon to show the `/pair` QR code, copy your iPad URL, toggle Campus Stealth Mode, or control Agent system notifications.

### Option B: Run from Source (Developers)
- **Finder Launch**: Double-click **`start_airdesk.command`** in Finder — automatically initializes `backend/.venv`, builds the frontend, and starts the macOS menu bar app (`scripts/tray_macos.py`).
- **Headless CLI**:
  ```bash
  backend/.venv/bin/python scripts/launch_airdesk.py --lan
  ```
  > Note: iPad / LAN mode needs no `adb`. Pass `--adb` if you also want to auto-download Android Platform-Tools for wired Android / HarmonyOS tablets on macOS.

---

<a id="highlights"></a>
## 🎯 Highlights

- **Fluid Lyrics & Cover Gestures**: Reads Windows global SMTC (Spotify, Apple Music, NetEase Cloud Music, QQ Music, browsers) and macOS AppleScript/JXA players (Apple Music, Spotify, VLC). Features frameless `30px` rounded covers, 10s tidal ambient glow, **1.4s 400-shard diagonal wind dispersal**, pre-lit synced lyrics, plus **swipe left/right to skip, double-tap to like, single-tap play/pause**, and Pure Focus mode.
- **AI Coding Dynamic Island**: Zero-config local read-only monitoring for **Antigravity**, **Codex**, and **Claude Code** (auto-stacked carousel when multiple agents run). Expands to a 4-stage phase track & recent activity trail; triggers **amber edge breathing glow when waiting for your input** and an **emerald light result card** (modified files + duration + 1-click archive) on completion.
- **Agent System Notifications (Cross-Device)**:
  - **macOS Menu Bar Toggle**: Both native `AirDesk.app` and `tray_macos.py` expose an **Agent System Notifications** toggle powered by `UNUserNotificationCenter` for completed, waiting-for-user, and error states;
  - **iPadOS Native Notifications**: The native iPad shell delivers `UNUserNotificationCenter` alerts with an inline **Acknowledge / Archive** action right from the notification banner;
  - **Frontend Dock 3-Mode Switch**: Toggle freely between **System Notifications** (`系统通知`), **Notifications + Dynamic Island** (`通知 + 灵动岛`), and **Dynamic Island Only** (`仅灵动岛`) in the bottom quick bar.
- **Practical Desk Touches**: **1-click Headphones ⇄ Speaker switcher** tucked inside the floating volume capsule (native Windows COM `IPolicyConfig` / macOS `CoreAudio`, zero external deps); 3-state CPU/GPU/VRAM/Temp badge (`always / high-load auto / hidden`, supporting Windows NVIDIA GPUs and macOS Apple Silicon / Intel GPUs); StandBy big clock with host-cached weather, circadian ambient glow (day / dusk / night), **local-only Daily Footprint quiet card** (songs, top loop, AI completions, focus minutes + 1-tap `1080×1350` PNG share export), and graceful 5-second fallback to local clock on disconnect.
- **Native Shells & Selectable USB Eco Mode**: Zero-dependency `66 KB AirDesk.apk` for Android (immersive fullscreen, `FLAG_KEEP_SCREEN_ON`, 4-way auto-rotation, 5 independent USB Eco switches with per-item hot-restore); plus a native iPadOS `WKWebView` shell with dual-transport AWDL + `usbmuxd` USB tunneling.

---

<a id="compatibility"></a>
## 📱 Compatibility & Campus Network Guide

| Device | Connection | Status | Notes |
| :--- | :--- | :---: | :--- |
| **Android & HarmonyOS 2 / 3 / 4 Tablets** (Android 8.0+) | USB Wired + 66 KB Native APK | **Full Support** | Primary-tuned on 3:2 11.5" MatePad Air (HarmonyOS 4.2); full USB `adb reverse` + APK support (ROM-specific 60Hz keys gracefully skip if unsupported) |
| **HarmonyOS NEXT 5.0+ Tablets** | LAN Wi-Fi Browser PWA | **Browser PWA** | HarmonyOS NEXT 5.0+ no longer runs Android APKs or standard ADB; connect over LAN with the 4-digit PIN in the system browser |
| **Android Phones** (Android 8.0+) | USB Wired / LAN | **Responsive Support** | Isolated `<540px` portrait & `<430px` landscape breakpoints with 24px edge-swipe guard |
| **iPadOS (Safari PWA)** | LAN / Bonjour `.local` / USB Internet Sharing | **Ready Out of the Box** | Scan Mac `/pair` QR for auto-PIN login, then Add to Home Screen (disable Auto-Lock in iPadOS Settings) |
| **iPadOS (Native Shell `ipad-shell/`)** | Wireless AWDL TLS-PSK + Wired `usbmuxd` USB | **Dual-Transport Native** | Keep-awake fullscreen `WKWebView`, bypasses campus AP isolation, native Agent notifications; requires Xcode to sign & install |

### iPadOS & Campus Network Setup

1. **iPadOS Safari PWA (Zero Build Required)**:
   - Open **Show iPad Pairing QR** from the Mac menu bar (or visit `http://127.0.0.1:18720/pair`). Scanning the QR on your iPad **auto-fills the 4-digit PIN** and connects preferentially via Bonjour **`http://<Mac>.local:18720`**.
   - **Behind AP-isolated Campus Wi-Fi?** Plug the iPad into your Mac over USB and enable **System Settings → General → Sharing → Internet Sharing** to **iPad USB**. AirDesk `/pair` automatically detects the **`bridge100`** USB network interface so Safari connects directly over the cable.
2. **iPadOS Native Shell ([`ipad-shell/`](ipad-shell/))**:
   - **True Fullscreen Companion**: Native keep-awake `WKWebView` (`isIdleTimerDisabled = true`, obsidian `#07080B` canvas, hidden status bar & Home indicator, `window.AirDeskNative` JS Bridge parity).
   - **Wireless AWDL + Automatic Wired USB Upgrade**: Connects wirelessly peer-to-peer via **Apple AWDL TLS 1.2 PSK** (`_airdesk._tcp`) even when Wi-Fi AP isolation blocks LAN traffic; plugging in a USB-C / Lightning cable automatically upgrades to a **`usbmuxd` wired tunnel (`:18725`)** and falls back seamlessly to AWDL when unplugged.
   - **Campus Stealth Mode**: Turn off **Allow LAN / Safari Access (`0.0.0.0`)** in the Mac menu bar to bind strictly to `127.0.0.1` — zero ports exposed on shared campus Wi-Fi while the native iPad shell stays connected over AWDL TLS-PSK or USB `usbmuxd`.
   - **Native Agent Notifications**: Uses `UNUserNotificationCenter` with an inline **Acknowledge / Archive** action button directly in the notification.
   - **Build Status Transparency**: The core SwiftPM tunnel package **`AirDeskTunnelKit`** is continuously tested on macOS CI; building and signing the iPad app target **`ipad-shell/AirDesk.xcodeproj`** onto a physical iPad requires **Xcode** (a free personal Apple ID works — see [`ipad-shell/README.md`](ipad-shell/README.md)).

---

<a id="macos-notes"></a>
## 💻 macOS Platform Notes

AirDesk's macOS host strictly uses documented, zero-`sudo` system APIs without bypassing OS security boundaries:

- **GPU Telemetry (Apple Silicon & Intel)**: Queries `IOAccelerator` via sudo-free `/usr/sbin/ioreg` (no administrator privileges or `powermetrics` required) to report Apple Silicon (M1–M4 unified memory) and Intel GPU names, utilization, and memory usage.
- **Audio Output Switching & Volume**: Calls macOS **`CoreAudio`** directly through Python `ctypes` for 1-click Headphones ⇄ Speaker switching, virtual-device filtering, and volume/mute control with zero external binaries.
- **Media Metadata & Playback Controls**: Uses official macOS Automation (**AppleScript / JXA**) for **Apple Music**, **Spotify**, and **VLC**.
  - **Transparency**: **macOS 15.4+ restricts third-party access to private `MediaRemote.framework`**, and AirDesk intentionally stays within sanctioned public interfaces rather than attempting entitlement bypasses.
  - Windows `netease_probe.py` is **Windows-only**; on macOS, bilingual lyrics matching and `800×800` album art fallback use public APIs.

---

<a id="security"></a>
## 🔒 Privacy & Security Transparency

- **100% Local-First**: All media telemetry, AI task summaries, and hardware metrics stay strictly on `127.0.0.1`, your PIN-protected LAN, or an **AWDL TLS 1.2 PSK (`0x00A8`) encrypted tunnel**. No analytics, no telemetry uploads.
- **`AirDesk.apk` Verification (v1.1.0)**:
  - Size: `66,343 bytes`
  - SHA256: `EB5E86184C672EDC89BF08C405CB7CC4F1C52CC4545CA764C42B39AEAE354EBE`
  - Permissions: **Only `android.permission.INTERNET`** (`allowBackup="false"`). Full Java source & Gradle-free build script in [`android-shell/`](android-shell/).
- **NetEase Read-Only Probe (`netease_probe.py`, Windows-only)**: Strictly read-only lookup of the current song ID/position to fetch 800×800 covers & bilingual lyrics — zero memory writes, zero credential access, zero data exfiltration.
- **LAN 4-Digit PIN Rate Limiting & Campus Stealth Mode**: Localhost, Android USB `adb reverse`, and iPad USB `usbmuxd` run over loopback; non-loopback LAN clients require the 4-digit PIN (`backend/.cache/lan_pin.txt` from source or `~/Library/Application Support/AirDesk/lan_pin.txt` with `0600` permissions in native macOS `.app`) with **5-failure 60-second lockout** (`HTTP 429` / `WS 4429`) and strict WebSocket `Origin` validation. Disabling `0.0.0.0` activates Campus Stealth Mode.

---

## 🧭 Design Boundaries (Non-Goals) & Verified Devices

To preserve AirDesk's quiet, weightless desk-companion feel, the following are **explicitly out of scope**:
- **No chat / email / OS notification mirroring**: A calm companion screen should never become a noisy alert feed (system notifications are scoped strictly to AI coding agent milestones and can be switched to Dynamic Island-only anytime).
- **No generic widget marketplace or drag-and-drop dashboard**: One carefully crafted layout beats a cluttered patchwork.
- **No video-stream screen mirroring / virtual display drivers**: Dedicated streaming tools already exist; AirDesk stays cool and crisp via native client-side rendering.

> **Verified Devices**: Windows + Android primary-tuned on **Huawei MatePad Air 11.5" (2023 / HarmonyOS 4.2)**; macOS host live-verified on **Apple Silicon Mac** (native `/Applications/AirDesk.app`, AWDL bridge, Apple M4 GPU telemetry, CoreAudio switching). Tested another device? Submit a quick report via the [Device Compatibility template](.github/ISSUE_TEMPLATE/device_compatibility.md)!

---

## 🏗️ Project Structure & Dev / Test Commands

```text
airdesk/
├── .github/workflows/ci.yml  # Dual-platform GitHub Actions CI (Win/macOS pytest, frontend build, macOS Swift)
├── backend/                  # FastAPI + WebSocket server (Windows & macOS)
│   ├── pairing.py            # Pure-Python QR SVG encoder, LAN/Bonjour/bridge100 discovery & /pair page
│   ├── app_paths.py          # Runtime path abstraction (source repo vs ~/Library/Application Support/AirDesk)
│   ├── awdl_manager.py       # macOS AWDL TLS-PSK bridge supervisor
│   ├── ios_usb_manager.py    # Apple usbmuxd iPad USB tunnel manager
│   ├── collectors/           # Windows SMTC/NetEase probe, macOS JXA media/CoreAudio/ioreg GPU, lyrics, AI monitor, weather & daily stats
│   ├── native/macos/         # Native SwiftPM packages: AirDeskBridge (AWDL TLS-PSK) & AirDeskMacApp (menu bar app)
│   ├── tests/                # 185+ cross-platform automated backend regression tests
│   └── requirements.txt      # Cross-platform deps with OS markers (dev/test deps in requirements-dev.txt)
├── frontend/                 # React 19 + TypeScript + Vite + Tailwind CSS v4 fluid UI
├── android-shell/            # Zero-dependency 66 KB native Android WebView fullscreen shell & build script
├── ipad-shell/               # iPadOS native shell: AirDeskTunnelKit (SwiftPM) + AirDesk.xcodeproj
├── scripts/                  # build_macos_app.py packager, tray_macos.py / tray_airdesk.py, launch_airdesk.py & claude_hook.py
├── docs/                     # 100% production frontend GitHub Pages demo (~502 KB) & showcase media
├── start_airdesk.bat         # Windows 1-click setup & windowless tray launcher
├── restore_tablet.bat        # Windows 1-click tablet Eco-mode restore helper
├── start_airdesk.command     # macOS 1-click source setup & menu bar launcher
└── restore_tablet.command    # macOS 1-click tablet Eco-mode restore helper
```

```bash
# 1. Backend regression test suite (185+ tests; on Windows use .\backend\.venv\Scripts\python.exe)
backend/.venv/bin/python -m pip install -r backend/requirements-dev.txt
AIRDESK_DISABLE_NATIVE_BRIDGE=1 backend/.venv/bin/python -m pytest backend/tests -v

# 2. macOS & iPadOS native SwiftPM tests (3 packages)
(cd backend/native/macos/AirDeskBridge && swift test)
(cd backend/native/macos/AirDeskMacApp && swift test)
(cd ipad-shell/AirDeskTunnelKit && swift test)

# 3. Frontend typecheck & production build
cd frontend && pnpm typecheck && pnpm build
```

---

## 📄 License & Community

Licensed under **[GNU General Public License v3.0 (GPL-3.0)](LICENSE)**, based on upstream **[1105355879zzy/AirDesk](https://github.com/1105355879zzy/AirDesk)**.  
Special thanks to the upstream author **[1105355879zzy/AirDesk](https://github.com/1105355879zzy/AirDesk)** and the **[LINUX DO](https://linux.do)** open-source community!

<div align="center">
  If <b>AirDesk</b> brought your dusty tablet back to life, please consider giving it a ⭐ <b>Star</b>!
</div>
