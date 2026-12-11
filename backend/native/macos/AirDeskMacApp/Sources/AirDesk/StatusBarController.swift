import AppKit
import AirDeskMacAppCore
import Foundation

@MainActor
final class StatusBarController: NSObject {
    private let config: AppConfig
    private let settingsStore: SettingsStore
    private let supervisor: BackendSupervisor
    private let launchAgentManager: LaunchAgentManager
    private let alertTracker: AgentAlertTracker
    private let notifications: NotificationManager
    private let logger: AirDeskLogger
    private let onRequestQuit: () -> Void

    private let statusItem: NSStatusItem
    private let menu: NSMenu

    private let statusMenuItem: NSMenuItem
    private let lanToggleItem: NSMenuItem
    private let aiNotifyToggleItem: NSMenuItem
    private let autostartToggleItem: NSMenuItem

    private let loopbackSession: URLSession
    private var pollTimer: Timer?
    private var isPolling = false

    private var currentSettings: AppSettings
    private var latestSnapshot: AirDeskSnapshotResponse?
    private var latestLanInfo: LanInfoResponse?
    private var latestState: BackendLifecycleState = .starting
    private var openedInitialBrowser = false

    init(
        config: AppConfig,
        supervisor: BackendSupervisor,
        launchAgentManager: LaunchAgentManager,
        alertTracker: AgentAlertTracker,
        notifications: NotificationManager,
        logger: AirDeskLogger,
        onRequestQuit: @escaping () -> Void
    ) {
        self.config = config
        self.settingsStore = config.settingsStore
        self.supervisor = supervisor
        self.launchAgentManager = launchAgentManager
        self.alertTracker = alertTracker
        self.notifications = notifications
        self.logger = logger
        self.onRequestQuit = onRequestQuit
        self.currentSettings = settingsStore.read()

        let sessionConfig = URLSessionConfiguration.ephemeral
        sessionConfig.connectionProxyDictionary = [:]
        sessionConfig.timeoutIntervalForRequest = 1.5
        sessionConfig.timeoutIntervalForResource = 1.5
        sessionConfig.requestCachePolicy = .reloadIgnoringLocalCacheData
        self.loopbackSession = URLSession(configuration: sessionConfig)

        self.statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        self.menu = NSMenu()
        self.statusMenuItem = NSMenuItem(title: "正在启动后端...", action: nil, keyEquivalent: "")
        self.lanToggleItem = NSMenuItem(
            title: "允许局域网 / Safari 网页访问 (0.0.0.0，关闭=校园网隐身)",
            action: nil,
            keyEquivalent: ""
        )
        self.aiNotifyToggleItem = NSMenuItem(title: "Agent 任务系统通知", action: nil, keyEquivalent: "")
        self.autostartToggleItem = NSMenuItem(title: "开机自动启动", action: nil, keyEquivalent: "")

        super.init()

        configureStatusButton()
        buildMenu()
        refreshMenuStates()
        bindSupervisorState()
    }

    func startPolling() {
        stopPolling()
        let timer = Timer.scheduledTimer(withTimeInterval: 2.5, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.triggerPoll()
            }
        }
        timer.tolerance = 0.25
        pollTimer = timer
        triggerPoll()
    }

    func stopPolling() {
        pollTimer?.invalidate()
        pollTimer = nil
    }

    func handleSystemWake() {
        logger.log("macOS woke from sleep; verifying backend health...")
        supervisor.ensureAlive()
        triggerPoll()
    }

    func cleanup() {
        stopPolling()
        loopbackSession.invalidateAndCancel()
        NSStatusBar.system.removeStatusItem(statusItem)
    }

    // MARK: - UI Setup

    private func configureStatusButton() {
        if let button = statusItem.button {
            button.image = Self.makeMenuBarTemplateIcon()
            button.imagePosition = .imageOnly
            button.toolTip = "AirDesk"
        }
        statusItem.menu = menu
    }

    private func buildMenu() {
        statusMenuItem.isEnabled = false
        menu.addItem(statusMenuItem)

        let pairItem = NSMenuItem(
            title: "显示 iPad 配对二维码...",
            action: #selector(handleOpenPairPage),
            keyEquivalent: ""
        )
        pairItem.target = self
        menu.addItem(pairItem)

        let copyItem = NSMenuItem(
            title: "复制 iPad 访问地址",
            action: #selector(handleCopyIPadAddress),
            keyEquivalent: ""
        )
        copyItem.target = self
        menu.addItem(copyItem)

        let previewItem = NSMenuItem(
            title: "本机浏览器预览",
            action: #selector(handleOpenLocalPreview),
            keyEquivalent: ""
        )
        previewItem.target = self
        menu.addItem(previewItem)

        menu.addItem(.separator())

        lanToggleItem.target = self
        lanToggleItem.action = #selector(handleToggleLanAccess)
        menu.addItem(lanToggleItem)

        aiNotifyToggleItem.target = self
        aiNotifyToggleItem.action = #selector(handleToggleAINotifications)
        menu.addItem(aiNotifyToggleItem)

        let usbSubmenuItem = NSMenuItem(title: "Android / 鸿蒙 USB 平板", action: nil, keyEquivalent: "")
        let usbSubmenu = NSMenu(title: "Android / 鸿蒙 USB 平板")

        let openAppItem = NSMenuItem(
            title: "在平板打开 AirDesk App",
            action: #selector(handleOpenTabletApp),
            keyEquivalent: ""
        )
        openAppItem.target = self
        usbSubmenu.addItem(openAppItem)

        let openBrowserItem = NSMenuItem(
            title: "在平板浏览器打开",
            action: #selector(handleOpenTabletBrowser),
            keyEquivalent: ""
        )
        openBrowserItem.target = self
        usbSubmenu.addItem(openBrowserItem)

        let installAppItem = NSMenuItem(
            title: "安装 / 更新平板 App",
            action: #selector(handleInstallTabletApp),
            keyEquivalent: ""
        )
        installAppItem.target = self
        usbSubmenu.addItem(installAppItem)

        usbSubmenu.addItem(.separator())

        let restoreItem = NSMenuItem(
            title: "立即恢复平板设置",
            action: #selector(handleRestoreTablet),
            keyEquivalent: ""
        )
        restoreItem.target = self
        usbSubmenu.addItem(restoreItem)

        usbSubmenuItem.submenu = usbSubmenu
        menu.addItem(usbSubmenuItem)

        menu.addItem(.separator())

        autostartToggleItem.target = self
        autostartToggleItem.action = #selector(handleToggleAutostart)
        menu.addItem(autostartToggleItem)

        let openLogItem = NSMenuItem(
            title: "查看运行日志",
            action: #selector(handleOpenLog),
            keyEquivalent: ""
        )
        openLogItem.target = self
        menu.addItem(openLogItem)

        let restartItem = NSMenuItem(
            title: "重启 AirDesk 服务",
            action: #selector(handleRestartService),
            keyEquivalent: ""
        )
        restartItem.target = self
        menu.addItem(restartItem)

        let quitItem = NSMenuItem(
            title: "退出 AirDesk",
            action: #selector(handleQuit),
            keyEquivalent: "q"
        )
        quitItem.target = self
        menu.addItem(quitItem)
    }

    private func bindSupervisorState() {
        supervisor.setStateHandler { [weak self] newState in
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.latestState = newState
                switch newState {
                case .starting, .restarting, .bootstrapping, .failed, .stopping, .idle:
                    self.latestSnapshot = nil
                    self.latestLanInfo = nil
                case .running:
                    self.triggerPoll()
                }
                self.refreshMenuStates()
            }
        }
    }

    private func refreshMenuStates() {
        let effectiveLanEnabled = latestLanInfo?.lanEnabled ?? currentSettings.lanEnabled
        statusMenuItem.title = StatusFormatter.format(
            state: latestState,
            snapshot: latestSnapshot,
            lanInfo: latestLanInfo,
            lanEnabled: effectiveLanEnabled
        )
        lanToggleItem.state = currentSettings.lanEnabled ? .on : .off
        aiNotifyToggleItem.state = currentSettings.aiNotificationsEnabled ? .on : .off
        autostartToggleItem.state = launchAgentManager.isEnabled() ? .on : .off
    }

    /// Razor-sharp 18x18pt template NSImage: geometric AirDesk aurora ring + center pearl dot.
    static func makeMenuBarTemplateIcon() -> NSImage {
        let size = NSSize(width: 18, height: 18)
        let image = NSImage(size: size, flipped: false) { _ in
            NSColor.black.setStroke()
            NSColor.black.setFill()

            let center = NSPoint(x: 9.0, y: 9.0)

            // Outer aurora orbit arc (crisp open halo with rounded caps)
            let outerArc = NSBezierPath()
            outerArc.appendArc(withCenter: center, radius: 6.7, startAngle: 28, endAngle: 332, clockwise: false)
            outerArc.lineWidth = 1.65
            outerArc.lineCapStyle = .round
            outerArc.stroke()

            // Subtle opposing inner crescent accent for depth
            let accentArc = NSBezierPath()
            accentArc.appendArc(withCenter: center, radius: 4.3, startAngle: 215, endAngle: 35, clockwise: false)
            accentArc.lineWidth = 1.1
            accentArc.lineCapStyle = .round
            accentArc.stroke()

            // Luminous center dot
            let dotRadius: CGFloat = 2.0
            let dotRect = NSRect(
                x: center.x - dotRadius,
                y: center.y - dotRadius,
                width: dotRadius * 2,
                height: dotRadius * 2
            )
            NSBezierPath(ovalIn: dotRect).fill()

            return true
        }
        image.isTemplate = true
        return image
    }

    // MARK: - Loopback Polling

    private func triggerPoll() {
        guard !isPolling else { return }
        if case .running = latestState {
            // proceed
        } else {
            return
        }
        isPolling = true

        let session = loopbackSession
        let snapshotURL = config.localURL.appendingPathComponent("api/snapshot")
        let lanInfoURL = config.localURL.appendingPathComponent("api/lan-info")

        Task.detached(priority: .utility) { [weak self] in
            async let snapshotData = Self.fetchData(from: snapshotURL, session: session)
            async let lanInfoData = Self.fetchData(from: lanInfoURL, session: session)

            let snapBytes = await snapshotData
            let lanBytes = await lanInfoData

            let decodedSnapshot = snapBytes.flatMap { try? AgentAlertTracker.decodeSnapshot(from: $0) }
            let decodedLanInfo = lanBytes.flatMap { try? AgentAlertTracker.decodeLanInfo(from: $0) }

            await MainActor.run { [weak self] in
                guard let self else { return }
                self.isPolling = false
                if let decodedSnapshot {
                    self.latestSnapshot = decodedSnapshot
                    let alerts = self.alertTracker.process(snapshot: decodedSnapshot)
                    for alert in alerts {
                        self.notifications.send(
                            title: alert.title,
                            body: alert.body,
                            subtitle: alert.subtitle,
                            sound: alert.sound
                        )
                    }
                    if self.config.openBrowserOnStart && !self.openedInitialBrowser {
                        self.openedInitialBrowser = true
                        let target = self.currentSettings.lanEnabled ? self.config.pairURL : self.config.localURL
                        NSWorkspace.shared.open(target)
                    }
                }
                if let decodedLanInfo {
                    self.latestLanInfo = decodedLanInfo
                }
                self.refreshMenuStates()
            }
        }
    }

    private nonisolated static func fetchData(from url: URL, session: URLSession) async -> Data? {
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 1.5
        do {
            let (data, response) = try await session.data(for: request)
            guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
                return nil
            }
            return data
        } catch {
            return nil
        }
    }

    // MARK: - Menu Actions

    @objc private func handleOpenPairPage() {
        NSWorkspace.shared.open(config.pairURL)
    }

    @objc private func handleOpenLocalPreview() {
        NSWorkspace.shared.open(config.localURL)
    }

    @objc private func handleCopyIPadAddress() {
        let fallbackURL = config.localURL.absoluteString
        let cachedInfo = latestLanInfo
        let session = loopbackSession
        let lanInfoURL = config.localURL.appendingPathComponent("api/lan-info")

        Task.detached(priority: .userInitiated) { [weak self] in
            let freshInfo: LanInfoResponse?
            if let data = await Self.fetchData(from: lanInfoURL, session: session) {
                freshInfo = try? AgentAlertTracker.decodeLanInfo(from: data)
            } else {
                freshInfo = cachedInfo
            }

            let target = (freshInfo?.recommendedUrl.isEmpty == false ? freshInfo?.recommendedUrl : nil) ?? fallbackURL
            let pin = freshInfo?.pin.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let pinSuffix = pin.isEmpty ? "" : "（配对码 \(pin)）"

            await MainActor.run { [weak self] in
                guard let self else { return }
                if let freshInfo {
                    self.latestLanInfo = freshInfo
                    self.refreshMenuStates()
                }
                let pasteboard = NSPasteboard.general
                pasteboard.clearContents()
                let copied = pasteboard.setString(target, forType: .string)
                if copied {
                    self.notifications.send(
                        title: "AirDesk 已复制地址",
                        body: "\(target)\(pinSuffix)"
                    )
                } else {
                    self.notifications.send(
                        title: "AirDesk",
                        body: "复制失败，请手动打开：\(target)"
                    )
                }
            }
        }
    }

    @objc private func handleToggleLanAccess() {
        let nextEnabled = !currentSettings.lanEnabled
        do {
            try settingsStore.setLanEnabled(nextEnabled)
            currentSettings.lanEnabled = nextEnabled
        } catch {
            logger.log("Failed to persist lan_enabled=\(nextEnabled): \(error.localizedDescription)")
            notifications.send(title: "AirDesk", body: "无法保存网络模式设置，请检查权限或日志。")
            return
        }

        refreshMenuStates()
        let nextHost = nextEnabled ? "0.0.0.0" : "127.0.0.1"
        notifications.send(
            title: "AirDesk 网络模式切换",
            body: nextEnabled
                ? "正在重启并开放局域网 0.0.0.0（支持 Safari PWA / 家庭局域网）..."
                : "正在切换为校园网隐身模式（仅本机 127.0.0.1 + AWDL / USB 直连，不向 Wi-Fi 暴露端口）..."
        )
        alertTracker.reprime()
        supervisor.restart(host: nextHost)
    }

    @objc private func handleToggleAINotifications() {
        let nextEnabled = !currentSettings.aiNotificationsEnabled
        do {
            try settingsStore.setAINotificationsEnabled(nextEnabled)
            currentSettings.aiNotificationsEnabled = nextEnabled
            alertTracker.enabled = nextEnabled
        } catch {
            logger.log("Failed to persist ai_notifications_enabled=\(nextEnabled): \(error.localizedDescription)")
            notifications.send(title: "AirDesk", body: "无法保存通知开关设置。")
            return
        }
        refreshMenuStates()
    }

    @objc private func handleToggleAutostart() {
        let nextEnabled = !launchAgentManager.isEnabled()
        let execPath = LaunchAgentManager.defaultExecutablePath()
        do {
            try launchAgentManager.setEnabled(nextEnabled, executablePath: execPath)
        } catch {
            logger.log("Failed to update LaunchAgent autostart=\(nextEnabled): \(error.localizedDescription)")
            notifications.send(title: "AirDesk", body: "更新开机自启失败：\(error.localizedDescription)")
        }
        refreshMenuStates()
    }

    @objc private func handleOpenLog() {
        logger.rotateIfNeeded()
        let fm = FileManager.default
        let dir = config.logFile.deletingLastPathComponent()
        try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        if !fm.fileExists(atPath: config.logFile.path) {
            fm.createFile(atPath: config.logFile.path, contents: Data())
        }
        NSWorkspace.shared.open(config.logFile)
    }

    @objc private func handleRestartService() {
        notifications.send(title: "AirDesk", body: "正在重启 AirDesk 后台服务...")
        alertTracker.reprime()
        supervisor.restart(host: nil)
    }

    @objc private func handleQuit() {
        onRequestQuit()
    }

    // MARK: - Android / HarmonyOS USB Submenu Actions

    @objc private func handleOpenTabletApp() {
        let script = """
        import asyncio, sys
        from backend.usb_manager import UsbManager, ensure_adb_installed, locate_adb, open_tablet_app
        port = int(sys.argv[1])
        adb = locate_adb() or asyncio.run(ensure_adb_installed())
        if adb is None:
            print("未检测到 adb，请先安装 Android Platform-Tools。")
            raise SystemExit(2)
        mgr = UsbManager(port)
        asyncio.run(mgr.check())
        ok, status = open_tablet_app(adb, port, auto_install=True, serial=mgr.last_serial)
        if not ok:
            print(f"未能启动平板 App（{status}），可改用浏览器网页模式。")
            raise SystemExit(1)
        print("已在平板打开 AirDesk App。")
        """
        runUSBPythonAction(
            label: "AirDesk 平板 App",
            arguments: ["-c", script, "\(config.port)"]
        )
    }

    @objc private func handleOpenTabletBrowser() {
        let script = """
        import asyncio, sys
        from backend.usb_manager import UsbManager, ensure_adb_installed, locate_adb, open_tablet_browser
        port = int(sys.argv[1])
        adb = locate_adb() or asyncio.run(ensure_adb_installed())
        if adb is None:
            print("未检测到 adb，请先安装 Android Platform-Tools。")
            raise SystemExit(2)
        mgr = UsbManager(port)
        asyncio.run(mgr.check())
        ok = open_tablet_browser(adb, port, serial=mgr.last_serial)
        if not ok:
            print("未检测到已连接的 Android/鸿蒙 USB 平板。")
            raise SystemExit(1)
        print("已在平板浏览器打开 AirDesk。")
        """
        runUSBPythonAction(
            label: "AirDesk 平板浏览器",
            arguments: ["-c", script, "\(config.port)"]
        )
    }

    @objc private func handleInstallTabletApp() {
        runUSBPythonAction(
            label: "AirDesk 平板 App 安装",
            arguments: [config.launchScript.path, "--port", "\(config.port)", "--install-app", "--adb"]
        )
    }

    @objc private func handleRestoreTablet() {
        let controlURL = config.localURL.appendingPathComponent("api/control")
        let session = loopbackSession
        Task.detached(priority: .userInitiated) { [weak self] in
            // Best-effort disable live eco mode before running CLI restore.
            var req = URLRequest(url: controlURL)
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = Data("{\"type\":\"tablet_eco_mode\",\"enabled\":false}".utf8)
            req.timeoutInterval = 3.0
            _ = try? await session.data(for: req)

            await MainActor.run { [weak self] in
                guard let self else { return }
                self.runUSBPythonAction(
                    label: "AirDesk 平板恢复",
                    arguments: [self.config.launchScript.path, "--port", "\(self.config.port)", "--restore-tablet"]
                )
            }
        }
    }

    private func runUSBPythonAction(label: String, arguments: [String]) {
        let cfg = config
        let sup = supervisor
        let log = logger
        let notif = notifications

        DispatchQueue.global(qos: .userInitiated).async {
            let pythonURL: URL
            if let resolved = sup.resolvedPythonExecutable {
                pythonURL = resolved
            } else if FileManager.default.isExecutableFile(atPath: cfg.venvPython.path) {
                pythonURL = cfg.venvPython
            } else {
                notif.send(title: label, body: "Python 运行环境尚未就绪，请稍后再试。")
                return
            }

            var env = BackendSupervisor.buildBackendEnvironment(config: cfg, host: sup.currentHost)
            env["PYTHONPATH"] = cfg.appPayloadDir.path

            log.log("Running USB tablet action [\(label)]...")
            let result = PythonRuntimeManager.runSyncCommand(
                executableURL: pythonURL,
                arguments: ["-B"] + arguments,
                environment: env,
                currentDirectoryURL: cfg.appPayloadDir,
                timeout: 120.0
            )
            let message = result.output
                .split(whereSeparator: \.isNewline)
                .map(String.init)
                .last?
                .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            log.log("USB tablet action [\(label)] finished (exit=\(result.exitCode)): \(message)")

            let displayMessage: String
            if !message.isEmpty {
                displayMessage = message
            } else if result.exitCode == 0 {
                displayMessage = "操作已完成。"
            } else {
                displayMessage = "操作未完成（exit=\(result.exitCode)），请查看运行日志。"
            }
            notif.send(title: label, body: displayMessage)
        }
    }
}
