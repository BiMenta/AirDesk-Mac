import AirDeskTunnelKit
import Combine
import Foundation
import Network
import UIKit

/// Connection lifecycle displayed by the pairing overlay and web view shell.
public enum TunnelConnectionState: Equatable {
    case disconnected
    case connecting(String)
    case connected(transport: MuxTransportMode, peerName: String)
}

/// Orchestrates `LocalLoopbackProxy`, `USBListenerService` (port 18725), `AWDLBrowserService` (`_airdesk._tcp`),
/// Keychain credentials, automatic USB priority upgrade, and seamless AWDL failover.
@MainActor
public final class TunnelCoordinator: ObservableObject {
    /// Fixed preferred loopback port for permanent `WKWebView` `localStorage` across launches
    /// (falls back automatically to `127.0.0.1:0` if busy).
    private static let preferredLoopbackPort: UInt16 = 18726

    @Published public private(set) var connectionState: TunnelConnectionState = .disconnected
    @Published public private(set) var discoveredMacs: [DiscoveredMac] = []
    @Published public private(set) var localProxyURL: URL?
    @Published public private(set) var activeWebURL: URL?
    @Published public private(set) var transportMode: MuxTransportMode?
    @Published public private(set) var usbConnected = false
    @Published public private(set) var awdlConnected = false
    @Published public private(set) var lastRTTMs: Int?
    @Published public private(set) var statusMessage = "正在监听 USB 线缆并搜索附近 Mac…"
    @Published public private(set) var errorMessage: String?
    @Published public private(set) var webReloadToken = UUID()

    @Published public var pinInput: String = ""
    @Published public var manualURLInput: String = ""
    @Published public var preferredMacName: String = ""
    @Published public var showPairingOverlay = true

    public var isConnected: Bool {
        if case .connected = connectionState { return true }
        return false
    }

    /// Base URL for `/api/snapshot` and `/api/control` (prefers the local USB/AWDL loopback proxy).
    public var activeControlBaseURL: URL? {
        if usbConnected || awdlConnected {
            return localProxyURL
        }
        return manualDirectURL ?? localProxyURL
    }

    public let notificationManager: NotificationManager

    private let localProxy = LocalLoopbackProxy(preferredPort: TunnelCoordinator.preferredLoopbackPort)
    private let usbListener = USBListenerService(port: USBListenerService.defaultPort)
    private let awdlBrowser = AWDLBrowserService(serviceType: TLSPSKConfig.serviceType, includePeerToPeer: true)

    private var usbSession: MuxClientSession?
    private var awdlSession: MuxClientSession?
    private var activeAWDLMac: DiscoveredMac?
    private var manualDirectURL: URL?

    private var hasStarted = false
    private var awdlRetryTask: Task<Void, Never>?
    private var awdlRetryAttempt = 0
    private var suppressAutoAWDLForAuthError = false
    private var backgroundPollTask: Task<Void, Never>?
    private var backgroundTaskID: UIBackgroundTaskIdentifier = .invalid
    private var primeSnapshotTask: Task<Void, Never>?

    public init(notificationManager: NotificationManager = .shared) {
        self.notificationManager = notificationManager
        pinInput = KeychainStore.load(.pin) ?? ""
        preferredMacName = KeychainStore.load(.preferredMacName) ?? ""
        manualURLInput = KeychainStore.load(.manualURL) ?? ""
        self.notificationManager.controlBaseURLProvider = { [weak self] in
            self?.activeControlBaseURL
        }
        configureCallbacks()
    }

    /// Starts the local loopback proxy, USB usbmuxd listener (127.0.0.1:18725), and AWDL Bonjour browser.
    public func start() {
        guard !hasStarted else { return }
        hasStarted = true

        Task {
            await startServices()
        }
    }

    /// Refreshes listeners and reconnects gracefully after iPad wakes or returns to foreground.
    public func handleSceneBecameActive() {
        stopBackgroundSnapshotPolling()
        notificationManager.refreshAuthorizationStatus()
        guard hasStarted else { return }
        if localProxy.listeningPort == nil {
            Task { await ensureLocalProxyStarted() }
        }
        if !usbListener.isListening {
            startUSBListener()
        }
        awdlBrowser.start()
        if !usbConnected && !awdlConnected && !suppressAutoAWDLForAuthError {
            tryAutoConnectAWDL()
        }
    }

    /// Cancels foreground retry timers and briefly polls `/api/snapshot` inside iPadOS's background
    /// execution window so Agent completions shortly after switching apps still trigger system alerts.
    public func handleSceneEnteredBackground() {
        awdlRetryTask?.cancel()
        awdlRetryTask = nil
        startBackgroundSnapshotPolling()
    }

    /// Manually connects to a discovered Mac over AWDL TLS-PSK using the current PIN.
    public func connectToMac(_ mac: DiscoveredMac, pin overridePin: String? = nil) {
        let candidatePin = (overridePin ?? pinInput).trimmingCharacters(in: .whitespacesAndNewlines)
        guard QRPairingParser.isValidPin(candidatePin) else {
            errorMessage = "请输入 4–16 位配对码后再连接"
            showPairingOverlay = true
            return
        }

        suppressAutoAWDLForAuthError = false
        errorMessage = nil
        pinInput = candidatePin
        preferredMacName = mac.name
        manualDirectURL = nil

        _ = KeychainStore.save(candidatePin, for: .pin)
        _ = KeychainStore.save(mac.name, for: .preferredMacName)

        dialAWDL(mac: mac, pin: candidatePin)
    }

    /// Saves PIN and immediately connects to preferred/first discovered Mac over AWDL.
    public func submitPinAndConnect() {
        let trimmed = pinInput.trimmingCharacters(in: .whitespacesAndNewlines)
        guard QRPairingParser.isValidPin(trimmed) else {
            errorMessage = "配对码需为 4–16 位字符（见 Mac 菜单栏或 /pair 页面）"
            return
        }

        suppressAutoAWDLForAuthError = false
        errorMessage = nil
        pinInput = trimmed
        _ = KeychainStore.save(trimmed, for: .pin)

        if let target = selectBestDiscoveredMac() {
            connectToMac(target, pin: trimmed)
        } else {
            statusMessage = "配对码已保存，正在等待附近 Mac 的 AWDL 广播…"
        }
    }

    /// Handles a scanned QR string from Mac's `/pair` page (`http://.../?pin=1234`, raw PIN, or URL).
    public func handleScannedQR(_ raw: String) {
        guard let parsed = QRPairingParser.parse(raw) else {
            errorMessage = "无法识别该二维码，请扫描 Mac 端 AirDesk /pair 页面上的配对码"
            return
        }

        suppressAutoAWDLForAuthError = false
        errorMessage = nil

        if let pin = parsed.pin {
            pinInput = pin
            _ = KeychainStore.save(pin, for: .pin)
        }
        if let macName = parsed.suggestedMacName {
            preferredMacName = macName
            _ = KeychainStore.save(macName, for: .preferredMacName)
        }
        if let fallbackURL = parsed.url ?? parsed.baseURL {
            manualURLInput = fallbackURL.absoluteString
            _ = KeychainStore.save(fallbackURL.absoluteString, for: .manualURL)
        }

        // Priority 1: Already connected over USB -> dismiss overlay immediately
        if usbConnected {
            showPairingOverlay = false
            return
        }

        // Priority 2: Connect over AWDL TLS-PSK if Mac is discovered and PIN is valid
        if let pin = parsed.pin ?? (QRPairingParser.isValidPin(pinInput) ? pinInput : nil),
           let target = selectBestDiscoveredMac(matchingName: parsed.suggestedMacName) {
            connectToMac(target, pin: pin)
            return
        }

        // Priority 3: Wait briefly for AWDL discovery; if still absent and QR had a direct URL, fall back to LAN URL
        if let directURL = parsed.url ?? parsed.baseURL {
            statusMessage = "已识别配对信息，优先尝试 AWDL 隔空直连…"
            awdlRetryTask?.cancel()
            awdlRetryTask = Task { [weak self] in
                try? await Task.sleep(nanoseconds: 1_800_000_000)
                guard let self, !Task.isCancelled else { return }
                if self.usbConnected || self.awdlConnected { return }
                if let target = self.selectBestDiscoveredMac(matchingName: parsed.suggestedMacName),
                   QRPairingParser.isValidPin(self.pinInput) {
                    self.connectToMac(target, pin: self.pinInput)
                } else {
                    self.activateManualURL(directURL)
                }
            }
        } else {
            statusMessage = "已保存配对码，正在搜索附近的 Mac…"
        }
    }

    /// Connects directly to a user-provided LAN / Tailscale URL as an optional fallback.
    public func connectManualURL(_ raw: String? = nil) {
        let text = (raw ?? manualURLInput).trimmingCharacters(in: .whitespacesAndNewlines)
        guard let parsed = QRPairingParser.parse(text),
              let url = parsed.url ?? parsed.baseURL else {
            errorMessage = "请输入有效的局域网或 Tailscale 地址（例如 http://192.168.1.10:18720/?pin=8492）"
            return
        }

        errorMessage = nil
        manualURLInput = url.absoluteString
        _ = KeychainStore.save(url.absoluteString, for: .manualURL)
        if let pin = parsed.pin {
            pinInput = pin
            _ = KeychainStore.save(pin, for: .pin)
        }

        activateManualURL(url)
    }

    /// Disconnects active AWDL / manual session and returns to the pairing screen.
    public func disconnectAndShowPairing() {
        stopBackgroundSnapshotPolling()
        primeSnapshotTask?.cancel()
        primeSnapshotTask = nil
        awdlRetryTask?.cancel()
        awdlRetryTask = nil
        awdlSession?.close(reason: "user_disconnected")
        awdlSession = nil
        awdlConnected = false
        manualDirectURL = nil

        if !usbConnected {
            localProxy.setActiveSession(nil, closeExistingConnections: true)
            transportMode = nil
            connectionState = .disconnected
            statusMessage = "已断开连接，请选择附近的 Mac 或重新配对"
        }
        showPairingOverlay = true
    }

    /// Clears saved Keychain PIN and preferred host.
    public func forgetSavedPairing() {
        KeychainStore.clearAll()
        pinInput = ""
        preferredMacName = ""
        manualURLInput = ""
        suppressAutoAWDLForAuthError = false
        disconnectAndShowPairing()
    }

    // MARK: - Service Lifecycle

    private func configureCallbacks() {
        usbListener.onSessionConnected = { [weak self] session in
            Task { @MainActor in
                self?.handleUSBConnected(session)
            }
        }

        usbListener.onSessionDisconnected = { [weak self] sessionId, reason in
            Task { @MainActor in
                self?.handleUSBDisconnected(sessionId: sessionId, reason: reason)
            }
        }

        awdlBrowser.onMacsChanged = { [weak self] macs in
            Task { @MainActor in
                self?.handleDiscoveredMacsChanged(macs)
            }
        }

        awdlBrowser.onStateChanged = { [weak self] state in
            Task { @MainActor in
                guard let self else { return }
                if case .failed(let error) = state {
                    self.statusMessage = "局域网/AWDL 浏览受限：\(error.localizedDescription)"
                }
            }
        }
    }

    private func startServices() async {
        await ensureLocalProxyStarted()
        startUSBListener()
        awdlBrowser.start()
    }

    private func ensureLocalProxyStarted() async {
        do {
            let port = try await localProxy.start()
            localProxyURL = URL(string: "http://127.0.0.1:\(port)/")
            if (usbConnected || awdlConnected), let proxyURL = localProxyURL {
                switchActiveWebURL(to: proxyURL, forceReload: activeWebURL != proxyURL)
            }
        } catch {
            errorMessage = "本地回环代理启动失败：\(error.localizedDescription)"
        }
    }

    private func startUSBListener() {
        usbListener.start { [weak self] result in
            Task { @MainActor in
                guard let self else { return }
                if case .failure(let err) = result {
                    self.statusMessage = "USB 监听暂不可用（\(err.localizedDescription)），已启用 AWDL 搜索"
                }
            }
        }
    }

    // MARK: - USB Priority & AWDL Failover

    private func handleUSBConnected(_ session: MuxClientSession) {
        usbSession = session
        usbConnected = true
        errorMessage = nil
        manualDirectURL = nil

        session.onHello = { [weak self] hello in
            Task { @MainActor in
                guard let self, self.usbSession?.id == session.id else { return }
                let label = hello.name ?? "Mac (USB)"
                self.connectionState = .connected(transport: .usb, peerName: label)
            }
        }

        session.onRTT = { [weak self] rtt in
            Task { @MainActor in
                guard let self, self.usbSession?.id == session.id else { return }
                self.lastRTTMs = max(1, Int((rtt * 1000.0).rounded()))
            }
        }

        // Upgrade proxy immediately to USB (<1ms) and close existing AWDL streams so WebSocket migrates cleanly
        let wasAlreadyOnLocalProxy = (activeWebURL == localProxyURL && localProxyURL != nil)
        localProxy.setActiveSession(session, closeExistingConnections: true)
        transportMode = .usb
        connectionState = .connected(transport: .usb, peerName: session.peerHello?.name ?? "USB 直连 Mac")
        statusMessage = "已通过 USB 线缆直连 Mac（<1ms 零延迟）"
        showPairingOverlay = false

        if let proxyURL = localProxyURL {
            switchActiveWebURL(to: proxyURL, forceReload: !wasAlreadyOnLocalProxy)
        }
    }

    private func handleUSBDisconnected(sessionId: UUID, reason: String?) {
        guard usbSession?.id == sessionId else { return }
        usbSession = nil
        usbConnected = false

        // Seamless automatic failover to AWDL if already ready
        if let standbyAWDL = awdlSession, standbyAWDL.isReady {
            localProxy.setActiveSession(standbyAWDL, closeExistingConnections: true)
            transportMode = .awdl
            let name = activeAWDLMac?.name ?? standbyAWDL.peerHello?.name ?? "AirDesk Mac"
            connectionState = .connected(transport: .awdl, peerName: name)
            statusMessage = "USB 已断开，已自动无缝切换至 AWDL 隔空直连"
            showPairingOverlay = false
            return
        }

        // Otherwise drop active proxy session and immediately attempt AWDL reconnect
        localProxy.setActiveSession(nil, closeExistingConnections: true)

        if let fallbackURL = manualDirectURL {
            activateManualURL(fallbackURL)
            return
        }

        transportMode = nil
        connectionState = .disconnected
        statusMessage = "USB 已断开，正在尝试切换至 AWDL 隔空直连…"

        if !suppressAutoAWDLForAuthError {
            tryAutoConnectAWDL()
        }
        if !awdlConnected {
            showPairingOverlay = true
        }
    }

    private func handleDiscoveredMacsChanged(_ macs: [DiscoveredMac]) {
        discoveredMacs = macs
        if !awdlConnected && !suppressAutoAWDLForAuthError {
            tryAutoConnectAWDL()
        }
    }

    private func tryAutoConnectAWDL() {
        guard awdlSession == nil else { return }
        let savedPin = pinInput.trimmingCharacters(in: .whitespacesAndNewlines)
        guard QRPairingParser.isValidPin(savedPin) else { return }
        guard let target = selectBestDiscoveredMac() else { return }
        dialAWDL(mac: target, pin: savedPin)
    }

    private func dialAWDL(mac: DiscoveredMac, pin: String) {
        awdlRetryTask?.cancel()
        awdlRetryTask = nil

        if let old = awdlSession {
            awdlSession = nil
            old.close(reason: "awdl_redial")
        }

        activeAWDLMac = mac
        if !usbConnected {
            connectionState = .connecting("正在通过 AWDL TLS-PSK 连接 \(mac.name)…")
            statusMessage = "正在通过隔空直连加密握手（\(mac.name)）…"
        }

        let session = awdlBrowser.connect(to: mac, pin: pin, includePeerToPeer: true)
        awdlSession = session
        let sessionId = session.id

        session.onHello = { [weak self] hello in
            Task { @MainActor in
                guard let self, self.awdlSession?.id == sessionId else { return }
                if !self.usbConnected {
                    self.connectionState = .connected(transport: .awdl, peerName: hello.name ?? mac.name)
                }
            }
        }

        session.onRTT = { [weak self] rtt in
            Task { @MainActor in
                guard let self, self.awdlSession?.id == sessionId, !self.usbConnected else { return }
                self.lastRTTMs = max(1, Int((rtt * 1000.0).rounded()))
            }
        }

        session.onStateChange = { [weak self] newState in
            Task { @MainActor in
                self?.handleAWDLStateChange(session: session, mac: mac, state: newState)
            }
        }

        session.start()
    }

    private func handleAWDLStateChange(session: MuxClientSession, mac: DiscoveredMac, state: MuxSessionState) {
        guard awdlSession?.id == session.id else { return }

        switch state {
        case .ready:
            awdlConnected = true
            awdlRetryAttempt = 0
            errorMessage = nil
            suppressAutoAWDLForAuthError = false

            // Only take over LocalLoopbackProxy if USB is not currently connected
            if !usbConnected {
                let wasAlreadyOnLocalProxy = (activeWebURL == localProxyURL && localProxyURL != nil)
                localProxy.setActiveSession(session, closeExistingConnections: false)
                transportMode = .awdl
                connectionState = .connected(transport: .awdl, peerName: mac.name)
                statusMessage = "已通过 AWDL 隔空直连 \(mac.name)"
                showPairingOverlay = false
                if let proxyURL = localProxyURL {
                    switchActiveWebURL(to: proxyURL, forceReload: !wasAlreadyOnLocalProxy)
                }
            }

        case .closed(let reason):
            awdlConnected = false
            awdlSession = nil

            let isTLSError = (reason ?? "").lowercased().contains("tls")
            if isTLSError {
                suppressAutoAWDLForAuthError = true
                errorMessage = "TLS-PSK 握手失败：配对码可能不正确，请核对 Mac 端 4 位配对码"
                if !usbConnected {
                    localProxy.setActiveSession(nil, closeExistingConnections: true)
                    transportMode = nil
                    connectionState = .disconnected
                    showPairingOverlay = true
                }
                return
            }

            if !usbConnected {
                localProxy.setActiveSession(nil, closeExistingConnections: true)
                if let fallbackURL = manualDirectURL {
                    activateManualURL(fallbackURL)
                } else {
                    transportMode = nil
                    connectionState = .disconnected
                    statusMessage = "AWDL 连接已中断，正在自动重连 \(mac.name)…"
                    showPairingOverlay = true
                }
            }
            scheduleAWDLReconnect(mac: mac)

        case .idle, .connecting:
            break
        }
    }

    private func scheduleAWDLReconnect(mac: DiscoveredMac) {
        guard !suppressAutoAWDLForAuthError else { return }
        let savedPin = pinInput.trimmingCharacters(in: .whitespacesAndNewlines)
        guard QRPairingParser.isValidPin(savedPin) else { return }

        awdlRetryAttempt = min(awdlRetryAttempt + 1, 4)
        let delaySeconds = min(Double(awdlRetryAttempt) * 2.0, 8.0)

        awdlRetryTask?.cancel()
        awdlRetryTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(delaySeconds * 1_000_000_000))
            guard let self, !Task.isCancelled else { return }
            guard self.awdlSession == nil else { return }
            if let fresh = self.selectBestDiscoveredMac(matchingName: mac.name) {
                self.dialAWDL(mac: fresh, pin: savedPin)
            }
        }
    }

    private func activateManualURL(_ url: URL) {
        manualDirectURL = url
        transportMode = .lan
        let hostLabel = url.host ?? url.absoluteString
        connectionState = .connected(transport: .lan, peerName: hostLabel)
        statusMessage = "已通过手动地址直连 \(hostLabel)"
        showPairingOverlay = false
        switchActiveWebURL(to: url, forceReload: true)
    }

    private func switchActiveWebURL(to url: URL, forceReload: Bool) {
        let changed = (activeWebURL != url)
        activeWebURL = url
        if changed || forceReload {
            webReloadToken = UUID()
        }
        primeNotificationsSnapshotIfNeeded()
    }

    // MARK: - Background Snapshot Polling for Native Agent Alerts

    private func primeNotificationsSnapshotIfNeeded() {
        guard !notificationManager.tracker.isPrimed,
              activeControlBaseURL != nil else {
            return
        }
        primeSnapshotTask?.cancel()
        primeSnapshotTask = Task { [weak self] in
            // Allow the tunnel stream a brief moment to settle before requesting `/api/snapshot`.
            try? await Task.sleep(nanoseconds: 500_000_000)
            guard let self, !Task.isCancelled else { return }
            await self.fetchAndIngestSnapshot()
        }
    }

    private func startBackgroundSnapshotPolling() {
        stopBackgroundSnapshotPolling()
        guard isConnected,
              notificationManager.isEnabled,
              activeControlBaseURL != nil else {
            return
        }

        let taskId = UIApplication.shared.beginBackgroundTask(withName: "AirDeskAgentAlertPoll") { [weak self] in
            Task { @MainActor in
                self?.stopBackgroundSnapshotPolling()
            }
        }
        guard taskId != .invalid else { return }
        backgroundTaskID = taskId

        backgroundPollTask = Task { [weak self] in
            defer {
                Task { @MainActor [weak self] in
                    self?.endBackgroundTaskIfNeeded()
                }
            }

            while !Task.isCancelled {
                guard let self,
                      self.isConnected,
                      self.notificationManager.isEnabled else {
                    break
                }

                let remaining = UIApplication.shared.backgroundTimeRemaining
                if remaining != .greatestFiniteMagnitude && remaining < 3.0 {
                    break
                }

                await self.fetchAndIngestSnapshot()

                do {
                    try await Task.sleep(nanoseconds: 2_000_000_000)
                } catch {
                    break
                }
            }
        }
    }

    private func stopBackgroundSnapshotPolling() {
        backgroundPollTask?.cancel()
        backgroundPollTask = nil
        endBackgroundTaskIfNeeded()
    }

    private func endBackgroundTaskIfNeeded() {
        guard backgroundTaskID != .invalid else { return }
        let id = backgroundTaskID
        backgroundTaskID = .invalid
        UIApplication.shared.endBackgroundTask(id)
    }

    private func fetchAndIngestSnapshot() async {
        guard let baseURL = activeControlBaseURL,
              let url = snapshotURL(from: baseURL) else {
            return
        }

        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.timeoutInterval = 3.0

        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            guard let http = response as? HTTPURLResponse,
                  (200..<300).contains(http.statusCode) else {
                return
            }
            notificationManager.ingestSnapshotData(data)
        } catch {
            // Best-effort polling; transient disconnect or suspension is expected in background.
        }
    }

    private func snapshotURL(from baseURL: URL) -> URL? {
        guard var components = URLComponents(url: baseURL, resolvingAgainstBaseURL: false) else {
            return nil
        }
        components.path = "/api/snapshot"
        return components.url
    }

    private func selectBestDiscoveredMac(matchingName explicitName: String? = nil) -> DiscoveredMac? {
        guard !discoveredMacs.isEmpty else { return nil }

        let targetName = (explicitName ?? preferredMacName).trimmingCharacters(in: .whitespacesAndNewlines)
        if !targetName.isEmpty {
            if let exact = discoveredMacs.first(where: {
                $0.name.caseInsensitiveCompare(targetName) == .orderedSame
                    || $0.host.caseInsensitiveCompare(targetName) == .orderedSame
            }) {
                return exact
            }
        }
        return discoveredMacs.first
    }
}
