import AppKit
import AirDeskMacAppCore
import Darwin
import Foundation

@MainActor
final class AirDeskAppDelegate: NSObject, NSApplicationDelegate {
    private let config: AppConfig
    private let instanceLock: SingleInstanceLock
    private let logger: AirDeskLogger
    private let launchAgentManager: LaunchAgentManager
    private let alertTracker: AgentAlertTracker
    private let notifications: NotificationManager
    private let supervisor: BackendSupervisor

    private var statusBarController: StatusBarController?
    private var signalSources: [DispatchSourceSignal] = []
    private var wakeObserver: NSObjectProtocol?
    private var powerOffObserver: NSObjectProtocol?
    private var willTerminateObserver: NSObjectProtocol?
    private var didShutdown = false

    init(config: AppConfig, instanceLock: SingleInstanceLock, logger: AirDeskLogger) {
        self.config = config
        self.instanceLock = instanceLock
        self.logger = logger
        self.launchAgentManager = LaunchAgentManager(homeDirectory: config.homeDirectory)

        let settings = config.settingsStore.read()
        self.alertTracker = AgentAlertTracker(enabled: settings.aiNotificationsEnabled)
        self.notifications = NotificationManager(clickURL: config.localURL, logger: logger)
        self.supervisor = BackendSupervisor(
            config: config,
            initialHost: config.resolvedHost(settings: settings),
            logger: logger
        )
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApplication.shared.setActivationPolicy(.accessory)
        notifications.setup()

        let controller = StatusBarController(
            config: config,
            supervisor: supervisor,
            launchAgentManager: launchAgentManager,
            alertTracker: alertTracker,
            notifications: notifications,
            logger: logger,
            onRequestQuit: { [weak self] in
                self?.requestCleanQuit(reason: "menu_quit")
            }
        )
        statusBarController = controller

        registerSignalHandlers()
        registerWorkspaceObservers()

        logger.log(
            "AirDesk native menu bar started (port=\(config.port), host=\(supervisor.currentHost), "
                + "payload=\(config.appPayloadDir.path), dataDir=\(config.dataDir.path))"
        )

        supervisor.start()
        controller.startPolling()
    }

    func applicationWillTerminate(_ notification: Notification) {
        performSynchronizedShutdown(reason: "applicationWillTerminate")
    }

    private func registerSignalHandlers() {
        for sig in [SIGTERM, SIGINT] {
            Darwin.signal(sig, SIG_IGN)
            let source = DispatchSource.makeSignalSource(signal: sig, queue: .main)
            source.setEventHandler { [weak self] in
                self?.requestCleanQuit(reason: "signal_\(sig)")
            }
            source.resume()
            signalSources.append(source)
        }
    }

    private func registerWorkspaceObservers() {
        let workspaceCenter = NSWorkspace.shared.notificationCenter

        wakeObserver = workspaceCenter.addObserver(
            forName: NSWorkspace.didWakeNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.statusBarController?.handleSystemWake()
            }
        }

        powerOffObserver = workspaceCenter.addObserver(
            forName: NSWorkspace.willPowerOffNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.performSynchronizedShutdown(reason: "willPowerOff")
            }
        }

        willTerminateObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.willTerminateNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.performSynchronizedShutdown(reason: "willTerminateNotification")
            }
        }
    }

    private func requestCleanQuit(reason: String) {
        performSynchronizedShutdown(reason: reason)
        NSApplication.shared.terminate(nil)
    }

    private func performSynchronizedShutdown(reason: String) {
        guard !didShutdown else { return }
        didShutdown = true

        logger.log("Shutting down AirDesk cleanly (reason=\(reason))...")

        for source in signalSources {
            source.cancel()
        }
        signalSources.removeAll()

        let workspaceCenter = NSWorkspace.shared.notificationCenter
        if let wakeObserver {
            workspaceCenter.removeObserver(wakeObserver)
            self.wakeObserver = nil
        }
        if let powerOffObserver {
            workspaceCenter.removeObserver(powerOffObserver)
            self.powerOffObserver = nil
        }
        if let willTerminateObserver {
            NotificationCenter.default.removeObserver(willTerminateObserver)
            self.willTerminateObserver = nil
        }

        statusBarController?.cleanup()
        supervisor.stop()
        instanceLock.release()
        logger.log("AirDesk shutdown complete.")
    }
}

// MARK: - Entry Point

let config: AppConfig
do {
    config = try AppConfig.resolve()
} catch {
    fputs("AirDesk configuration error: \(error)\n", stderr)
    Darwin.exit(2)
}

let logger = AirDeskLogger(logFileURL: config.logFile)
let instanceLock = SingleInstanceLock(lockFileURL: config.lockFile)

do {
    switch try instanceLock.tryAcquire() {
    case .acquired:
        break
    case let .alreadyRunning(existingPID):
        logger.log("Duplicate launch detected (existing pid=\(existingPID.map(String.init) ?? "unknown")); opening pairing page and exiting 0.")
        NSWorkspace.shared.open(config.pairURL)
        Darwin.exit(0)
    }
} catch {
    logger.log("Failed to acquire single-instance lock at \(config.lockFile.path): \(error.localizedDescription)")
    fputs("AirDesk lock error: \(error.localizedDescription)\n", stderr)
    Darwin.exit(1)
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let delegate = AirDeskAppDelegate(config: config, instanceLock: instanceLock, logger: logger)
app.delegate = delegate
app.run()
