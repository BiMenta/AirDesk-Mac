import AirDeskTunnelKit
import SwiftUI

/// Dark obsidian + aurora glass pairing overlay shown when disconnected or toggled via
/// 3-finger tap / top-right corner long-press.
public struct PairingOverlayView: View {
    @ObservedObject var coordinator: TunnelCoordinator
    @ObservedObject var notificationManager: NotificationManager
    @State private var showQRScanner = false
    @State private var showAdvancedLAN = false
    @FocusState private var pinFieldFocused: Bool

    private let obsidianBg = Color(red: 7.0 / 255.0, green: 8.0 / 255.0, blue: 11.0 / 255.0)
    private let cardBg = Color(red: 18.0 / 255.0, green: 22.0 / 255.0, blue: 34.0 / 255.0).opacity(0.84)
    private let auroraSky = Color(red: 125.0 / 255.0, green: 211.0 / 255.0, blue: 252.0 / 255.0)
    private let auroraViolet = Color(red: 167.0 / 255.0, green: 139.0 / 255.0, blue: 250.0 / 255.0)
    private let auroraCyan = Color(red: 56.0 / 255.0, green: 189.0 / 255.0, blue: 248.0 / 255.0)
    private let emerald = Color(red: 52.0 / 255.0, green: 211.0 / 255.0, blue: 153.0 / 255.0)

    public init(
        coordinator: TunnelCoordinator,
        notificationManager: NotificationManager = .shared
    ) {
        self.coordinator = coordinator
        self.notificationManager = notificationManager
    }

    public var body: some View {
        ZStack {
            if coordinator.isConnected {
                Rectangle()
                    .fill(.ultraThinMaterial)
                    .opacity(0.65)
                    .ignoresSafeArea()
            }
            obsidianBg.opacity(coordinator.isConnected ? 0.78 : 0.98)
                .ignoresSafeArea()

            // Subtle ambient aurora glow
            RadialGradient(
                colors: [auroraViolet.opacity(0.14), auroraCyan.opacity(0.06), .clear],
                center: .top,
                startRadius: 20,
                endRadius: 520
            )
            .ignoresSafeArea()
            .allowsHitTesting(false)

            ScrollView(showsIndicators: false) {
                VStack(spacing: 22) {
                    headerSection
                    pinAndScanSection
                    nearbyMacsSection
                    notificationSettingsSection
                    advancedFallbackSection
                    footerHints
                }
                .padding(.horizontal, 28)
                .padding(.vertical, 32)
                .frame(maxWidth: 620)
                .frame(maxWidth: .infinity)
            }
        }
        .onAppear {
            notificationManager.refreshAuthorizationStatus()
        }
        .sheet(isPresented: $showQRScanner) {
            QRScannerSheet { scanned in
                coordinator.handleScannedQR(scanned)
            }
        }
    }

    // MARK: - Header

    private var headerSection: some View {
        HStack(alignment: .center, spacing: 16) {
            // Matching AirDesk aurora ring emblem
            ZStack {
                Circle()
                    .stroke(
                        LinearGradient(
                            colors: [auroraSky, auroraViolet, auroraCyan],
                            startPoint: .topLeading,
                            endPoint: .bottomTrailing
                        ),
                        lineWidth: 3.5
                    )
                    .frame(width: 44, height: 44)
                Circle()
                    .fill(Color.white.opacity(0.92))
                    .frame(width: 12, height: 12)
            }

            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 10) {
                    Text("AirDesk")
                        .font(.system(size: 26, weight: .semibold, design: .rounded))
                        .foregroundColor(.white)
                    transportBadge
                }
                Text(coordinator.statusMessage)
                    .font(.system(size: 13))
                    .foregroundColor(Color.white.opacity(0.65))
                    .lineLimit(2)
            }

            Spacer()

            if coordinator.isConnected {
                Button {
                    coordinator.showPairingOverlay = false
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundColor(.white.opacity(0.85))
                        .frame(width: 38, height: 38)
                        .background(Color.white.opacity(0.1), in: Circle())
                }
                .accessibilityLabel("返回 AirDesk 仪表盘")
            }
        }
    }

    @ViewBuilder
    private var transportBadge: some View {
        switch coordinator.transportMode {
        case .usb:
            badgePill(icon: "cable.connector", text: rttSuffix("USB 直连"), color: emerald)
        case .awdl:
            badgePill(icon: "wave.3.right", text: rttSuffix("隔空直连 AWDL"), color: auroraCyan)
        case .lan:
            badgePill(icon: "wifi", text: "局域网直连", color: auroraViolet)
        case .none:
            badgePill(icon: "dot.radiowaves.left.and.right", text: "等待连接", color: Color.white.opacity(0.55))
        }
    }

    private func rttSuffix(_ base: String) -> String {
        if let ms = coordinator.lastRTTMs {
            return "\(base) · \(ms)ms"
        }
        return base
    }

    private func badgePill(icon: String, text: String, color: Color) -> some View {
        HStack(spacing: 5) {
            Image(systemName: icon)
                .font(.system(size: 11, weight: .semibold))
            Text(text)
                .font(.system(size: 12, weight: .medium))
        }
        .foregroundColor(color)
        .padding(.horizontal, 10)
        .padding(.vertical, 5)
        .background(color.opacity(0.14), in: Capsule())
        .overlay(Capsule().stroke(color.opacity(0.3), lineWidth: 1))
    }

    // MARK: - PIN & QR Scanner Card

    private var pinAndScanSection: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Label("配对码 & 扫码直连", systemImage: "lock.shield")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundColor(.white.opacity(0.9))
                Spacer()
                Text("TLS-PSK 端到端加密")
                    .font(.system(size: 11, weight: .medium))
                    .foregroundColor(auroraSky.opacity(0.85))
            }

            HStack(spacing: 10) {
                TextField("输入 4–16 位配对码", text: $coordinator.pinInput)
                    .font(.system(size: 18, weight: .medium, design: .monospaced))
                    .foregroundColor(.white)
                    .keyboardType(.asciiCapable)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled(true)
                    .focused($pinFieldFocused)
                    .submitLabel(.go)
                    .onSubmit {
                        coordinator.submitPinAndConnect()
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 12)
                    .background(Color.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .stroke(Color.white.opacity(0.14), lineWidth: 1)
                    )

                Button {
                    pinFieldFocused = false
                    showQRScanner = true
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "qrcode.viewfinder")
                        Text("扫码")
                    }
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundColor(.white)
                    .padding(.horizontal, 16)
                    .padding(.vertical, 13)
                    .background(Color.white.opacity(0.1), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .stroke(Color.white.opacity(0.16), lineWidth: 1)
                    )
                }

                Button {
                    pinFieldFocused = false
                    coordinator.submitPinAndConnect()
                } label: {
                    Text("连接")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundColor(obsidianBg)
                        .padding(.horizontal, 18)
                        .padding(.vertical, 13)
                        .background(
                            LinearGradient(
                                colors: [auroraSky, auroraCyan],
                                startPoint: .leading,
                                endPoint: .trailing
                            ),
                            in: RoundedRectangle(cornerRadius: 12, style: .continuous)
                        )
                }
            }

            if let error = coordinator.errorMessage {
                HStack(spacing: 8) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .foregroundColor(.orange)
                    Text(error)
                        .font(.system(size: 12.5))
                        .foregroundColor(Color.orange.opacity(0.95))
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 9)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.orange.opacity(0.12), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            }
        }
        .padding(18)
        .background(cardBg, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .stroke(Color.white.opacity(0.1), lineWidth: 1)
        )
    }

    // MARK: - Nearby Macs (USB + AWDL)

    private var nearbyMacsSection: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Label("附近可用的 Mac", systemImage: "laptopcomputer")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundColor(.white.opacity(0.9))
                Spacer()
                Text("支持 USB 与 AWDL 绕过校园网隔离")
                    .font(.system(size: 11))
                    .foregroundColor(Color.white.opacity(0.5))
            }

            if coordinator.usbConnected {
                HStack(spacing: 12) {
                    Image(systemName: "cable.connector")
                        .font(.system(size: 20))
                        .foregroundColor(emerald)
                        .frame(width: 40, height: 40)
                        .background(emerald.opacity(0.14), in: RoundedRectangle(cornerRadius: 10, style: .continuous))

                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 8) {
                            Text("USB 物理线缆直连")
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundColor(.white)
                            badgePill(icon: "bolt.fill", text: "USB 最高优先", color: emerald)
                        }
                        Text("通过 Apple usbmuxd 直连本机服务，拔线自动切回 AWDL")
                            .font(.system(size: 12))
                            .foregroundColor(Color.white.opacity(0.6))
                    }

                    Spacer()

                    Button("进入画面") {
                        coordinator.showPairingOverlay = false
                    }
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundColor(obsidianBg)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 8)
                    .background(emerald, in: Capsule())
                }
                .padding(14)
                .background(emerald.opacity(0.08), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .stroke(emerald.opacity(0.32), lineWidth: 1)
                )
            }

            if coordinator.discoveredMacs.isEmpty {
                HStack(spacing: 12) {
                    ProgressView()
                        .tint(auroraSky)
                    VStack(alignment: .leading, spacing: 3) {
                        Text("正在搜索 _airdesk._tcp 隔空直连设备…")
                            .font(.system(size: 13.5, weight: .medium))
                            .foregroundColor(.white.opacity(0.85))
                        Text("请确保 Mac 已启动 AirDesk，Wi-Fi 处于开启状态（无需连入同一路由器，校园网隔离也可直连），或直接插上 USB-C 数据线。")
                            .font(.system(size: 12))
                            .foregroundColor(.white.opacity(0.5))
                    }
                }
                .padding(14)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.white.opacity(0.04), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            } else {
                VStack(spacing: 10) {
                    ForEach(coordinator.discoveredMacs) { mac in
                        discoveredMacRow(mac)
                    }
                }
            }
        }
        .padding(18)
        .background(cardBg, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .stroke(Color.white.opacity(0.1), lineWidth: 1)
        )
    }

    private func discoveredMacRow(_ mac: DiscoveredMac) -> some View {
        let isPreferred = mac.name.caseInsensitiveCompare(coordinator.preferredMacName) == .orderedSame
        return HStack(spacing: 12) {
            Image(systemName: "macbook")
                .font(.system(size: 20))
                .foregroundColor(auroraSky)
                .frame(width: 40, height: 40)
                .background(auroraSky.opacity(0.12), in: RoundedRectangle(cornerRadius: 10, style: .continuous))

            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 8) {
                    Text(mac.name)
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundColor(.white)
                    badgePill(icon: "wave.3.right", text: "AWDL", color: auroraCyan)
                    if isPreferred {
                        Text("上次配对")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundColor(auroraViolet)
                            .padding(.horizontal, 7)
                            .padding(.vertical, 2)
                            .background(auroraViolet.opacity(0.16), in: Capsule())
                    }
                }
                Text("TLS-\(mac.tlsMode.uppercased()) · 协议 v\(mac.protocolVersion)")
                    .font(.system(size: 12))
                    .foregroundColor(Color.white.opacity(0.55))
            }

            Spacer()

            Button {
                pinFieldFocused = false
                coordinator.connectToMac(mac)
            } label: {
                Text("连接")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundColor(.white)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 8)
                    .background(auroraCyan.opacity(0.22), in: Capsule())
                    .overlay(Capsule().stroke(auroraCyan.opacity(0.5), lineWidth: 1))
            }
        }
        .padding(12)
        .background(Color.white.opacity(0.045), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .stroke(Color.white.opacity(0.08), lineWidth: 1)
        )
    }

    // MARK: - Agent System Notifications

    private var notificationSettingsSection: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 10) {
                Label("Agent 任务系统通知", systemImage: "bell.badge")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundColor(.white.opacity(0.9))
                Spacer()
                notificationStatusBadge
            }

            Toggle(isOn: $notificationManager.isEnabled) {
                VStack(alignment: .leading, spacing: 3) {
                    Text("启用 iPadOS 原生通知横幅")
                        .font(.system(size: 14, weight: .medium))
                        .foregroundColor(.white)
                    Text("Antigravity / Codex / Claude Code 完成、等待确认或出错时推送提醒，支持下拉快捷归档")
                        .font(.system(size: 12))
                        .foregroundColor(.white.opacity(0.55))
                }
            }
            .tint(auroraCyan)
            .onChange(of: notificationManager.isEnabled) { enabled in
                if enabled && notificationManager.authorizationStatus == "notDetermined" {
                    notificationManager.requestAuthorization()
                }
            }

            if notificationManager.authorizationStatus == "notDetermined" {
                HStack(spacing: 12) {
                    Text("尚未授予系统通知权限，授权后前台与切屏后台均可收到任务提醒。")
                        .font(.system(size: 12))
                        .foregroundColor(.white.opacity(0.62))
                    Spacer()
                    Button {
                        notificationManager.requestAuthorization()
                    } label: {
                        Text("请求通知权限")
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundColor(obsidianBg)
                            .padding(.horizontal, 14)
                            .padding(.vertical, 8)
                            .background(
                                LinearGradient(
                                    colors: [auroraSky, auroraCyan],
                                    startPoint: .leading,
                                    endPoint: .trailing
                                ),
                                in: Capsule()
                            )
                    }
                }
                .padding(12)
                .background(auroraCyan.opacity(0.08), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .stroke(auroraCyan.opacity(0.24), lineWidth: 1)
                )
            } else if notificationManager.authorizationStatus == "denied" {
                HStack(spacing: 12) {
                    Image(systemName: "bell.slash.fill")
                        .foregroundColor(.orange)
                    Text("iPadOS 系统通知已被关闭，请前往系统设置开启以接收 Agent 提醒。")
                        .font(.system(size: 12))
                        .foregroundColor(Color.orange.opacity(0.95))
                    Spacer()
                    Button {
                        notificationManager.openSystemNotificationSettings()
                    } label: {
                        Text("打开设置")
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundColor(.white)
                            .padding(.horizontal, 14)
                            .padding(.vertical, 8)
                            .background(Color.orange.opacity(0.28), in: Capsule())
                            .overlay(Capsule().stroke(Color.orange.opacity(0.55), lineWidth: 1))
                    }
                }
                .padding(12)
                .background(Color.orange.opacity(0.1), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .stroke(Color.orange.opacity(0.3), lineWidth: 1)
                )
            }
        }
        .padding(18)
        .background(cardBg, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .stroke(Color.white.opacity(0.1), lineWidth: 1)
        )
    }

    @ViewBuilder
    private var notificationStatusBadge: some View {
        switch notificationManager.authorizationStatus {
        case "authorized":
            badgePill(icon: "checkmark.circle.fill", text: "已授权", color: emerald)
        case "denied":
            badgePill(icon: "bell.slash.fill", text: "已拒绝", color: .orange)
        default:
            badgePill(icon: "questionmark.circle", text: "未授权", color: auroraSky)
        }
    }

    // MARK: - Optional Manual LAN / Tailscale Fallback

    private var advancedFallbackSection: some View {
        DisclosureGroup(isExpanded: $showAdvancedLAN) {
            VStack(alignment: .leading, spacing: 10) {
                Text("若需要通过家庭局域网 IP 或 Tailscale 远程直连，可直接输入完整地址：")
                    .font(.system(size: 12))
                    .foregroundColor(.white.opacity(0.55))
                    .padding(.top, 6)

                HStack(spacing: 10) {
                    TextField("http://192.168.1.10:18720/?pin=8492", text: $coordinator.manualURLInput)
                        .font(.system(size: 13.5, design: .monospaced))
                        .foregroundColor(.white)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled(true)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 10)
                        .background(Color.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                .stroke(Color.white.opacity(0.12), lineWidth: 1)
                        )

                    Button("直连") {
                        coordinator.connectManualURL()
                    }
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundColor(.white)
                    .padding(.horizontal, 16)
                    .padding(.vertical, 10)
                    .background(auroraViolet.opacity(0.32), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .stroke(auroraViolet.opacity(0.5), lineWidth: 1)
                    )
                }

                if coordinator.isConnected || !coordinator.pinInput.isEmpty {
                    HStack(spacing: 14) {
                        if coordinator.isConnected {
                            Button("断开当前会话", role: .destructive) {
                                coordinator.disconnectAndShowPairing()
                            }
                            .font(.system(size: 12.5, weight: .medium))
                        }
                        Spacer()
                        Button("清除已保存配对码", role: .destructive) {
                            coordinator.forgetSavedPairing()
                        }
                        .font(.system(size: 12.5, weight: .medium))
                    }
                    .padding(.top, 6)
                }
            }
        } label: {
            Label("手动局域网 / Tailscale 地址（可选回退）", systemImage: "network")
                .font(.system(size: 13.5, weight: .medium))
                .foregroundColor(.white.opacity(0.75))
        }
        .tint(auroraSky)
        .padding(16)
        .background(cardBg.opacity(0.72), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .stroke(Color.white.opacity(0.08), lineWidth: 1)
        )
    }

    private var footerHints: some View {
        HStack(spacing: 16) {
            Label("已开启原生屏幕常亮", systemImage: "sun.max")
            Text("·")
            Label("三指轻点或长按右上角可随时呼出此面板", systemImage: "hand.tap")
        }
        .font(.system(size: 11.5))
        .foregroundColor(.white.opacity(0.45))
        .multilineTextAlignment(.center)
    }
}
