import AirDeskMacAppCore
import Darwin
import Foundation
import Testing

@Suite("BackendSupervisor Tests")
struct BackendSupervisorTests {
    private func makeTestConfig(root: URL, awdlExecutable: Bool = true) throws -> AppConfig {
        let fm = FileManager.default
        let appDir = root.appendingPathComponent("app", isDirectory: true)
        let dataDir = root.appendingPathComponent("data", isDirectory: true)
        let logFile = root.appendingPathComponent("logs/airdesk.log")
        let bridge = root.appendingPathComponent("bin/airdesk-awdl-bridge")

        try fm.createDirectory(at: appDir.appendingPathComponent("scripts"), withIntermediateDirectories: true)
        try fm.createDirectory(at: appDir.appendingPathComponent("frontend/dist"), withIntermediateDirectories: true)
        try fm.createDirectory(at: dataDir, withIntermediateDirectories: true)
        try fm.createDirectory(at: bridge.deletingLastPathComponent(), withIntermediateDirectories: true)

        if awdlExecutable {
            try Data("#!/bin/sh\nexit 0\n".utf8).write(to: bridge)
            try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: bridge.path)
        }

        return AppConfig(
            appPayloadDir: appDir,
            awdlBridgeBinary: bridge,
            dataDir: dataDir,
            venvDir: dataDir.appendingPathComponent("venv", isDirectory: true),
            logFile: logFile,
            lockFile: dataDir.appendingPathComponent("airdesk_18720.lock"),
            settingsFile: dataDir.appendingPathComponent("settings.json"),
            port: 18720,
            runningInsideAppBundle: true,
            homeDirectory: root.path
        )
    }

    @Test("Builds exact backend launch arguments and isolated internal-disk environment")
    func buildsDefaultLaunchSpec() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("airdesk-spec-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: tmp) }

        let cfg = try makeTestConfig(root: tmp, awdlExecutable: true)
        let spec = BackendSupervisor.defaultLaunchSpec(
            config: cfg,
            pythonExecutable: cfg.venvPython,
            host: "0.0.0.0",
            baseEnvironment: ["HOME": tmp.path]
        )

        #expect(spec.executableURL == cfg.venvPython)
        #expect(spec.arguments == [
            "-B",
            "-u",
            cfg.launchScript.path,
            "--port", "18720",
            "--host", "0.0.0.0",
            "--skip-adb",
            "--quiet",
        ])
        #expect(spec.currentDirectoryURL == cfg.appPayloadDir)
        #expect(spec.environment["AIRDESK_DATA_DIR"] == cfg.dataDir.path)
        #expect(spec.environment["AIRDESK_LOG_FILE"] == cfg.logFile.path)
        #expect(spec.environment["AIRDESK_AWDL_BRIDGE_BIN"] == cfg.awdlBridgeBinary.path)
        #expect(spec.environment["AIRDESK_FRONTEND_DIST"] == cfg.frontendDistDir.path)
        #expect(spec.environment["PYTHONUNBUFFERED"] == "1")
        #expect(spec.environment["PYTHONDONTWRITEBYTECODE"] == "1")
        #expect(spec.environment["PATH"] == cfg.cleanPath)
    }

    @Test("Rotates log file when exceeding max size")
    func rotatesOversizedLogFile() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("airdesk-log-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: tmp) }

        let logURL = tmp.appendingPathComponent("airdesk.log")
        try fm.createDirectory(at: tmp, withIntermediateDirectories: true)
        try Data(repeating: UInt8(ascii: "x"), count: 2048).write(to: logURL)

        let logger = AirDeskLogger(logFileURL: logURL, maxLogBytes: 1024)
        logger.log("fresh-entry")

        let text = try String(contentsOf: logURL, encoding: .utf8)
        #expect(text.contains("fresh-entry"))
        #expect(text.count < 1024)
    }

    @Test("CrashRestartBudget enforces max 3 retries inside rolling window")
    func crashRestartBudgetWindow() {
        var budget = CrashRestartBudget(maxRetriesInWindow: 3, windowSeconds: 60.0)
        let t0 = Date(timeIntervalSince1970: 1_700_000_000)

        #expect(budget.recordCrashAndShouldRestart(at: t0) == true)
        #expect(budget.recordCrashAndShouldRestart(at: t0.addingTimeInterval(5)) == true)
        #expect(budget.recordCrashAndShouldRestart(at: t0.addingTimeInterval(10)) == true)
        #expect(budget.recordCrashAndShouldRestart(at: t0.addingTimeInterval(15)) == false)

        // Once old crashes fall outside 60s window, retries are permitted again.
        #expect(budget.recordCrashAndShouldRestart(at: t0.addingTimeInterval(120)) == true)
    }

    @Test("Supervises child process, redirects logs, restarts cleanly, and leaves zero orphans on stop")
    func supervisesChildAndStopsCleanly() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("airdesk-sup-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: tmp) }

        let cfg = try makeTestConfig(root: tmp)
        let logger = AirDeskLogger(logFileURL: cfg.logFile)

        let supervisor = BackendSupervisor(
            config: cfg,
            initialHost: "127.0.0.1",
            logger: logger,
            restartBackoffSeconds: 0.1,
            gracefulShutdownTimeout: 1.5,
            runtimeResolver: { _, _, _ in URL(fileURLWithPath: "/bin/sh") },
            launchSpecBuilder: { cfg, _, host in
                BackendLaunchSpec(
                    executableURL: URL(fileURLWithPath: "/bin/sh"),
                    arguments: [
                        "-c",
                        "trap 'echo child-got-sigterm; exit 0' TERM; echo child-started-$AIRDESK_HOST; while true; do sleep 0.1; done",
                    ],
                    environment: BackendSupervisor.buildBackendEnvironment(config: cfg, host: host),
                    currentDirectoryURL: cfg.appPayloadDir
                )
            }
        )
        defer { supervisor.stop() }

        supervisor.start()

        let pid1 = waitForRunningPID(supervisor: supervisor, timeout: 3.0)
        #expect(pid1 != nil)

        // Restart with a new host -> old PID must exit and new PID must start
        supervisor.restart(host: "0.0.0.0")
        let pid2 = waitForDifferentRunningPID(supervisor: supervisor, previousPID: pid1, timeout: 4.0)
        #expect(pid2 != nil)
        #expect(pid2 != pid1)
        #expect(supervisor.currentHost == "0.0.0.0")

        supervisor.stop()
        #expect(supervisor.childPID == nil)
        if let pid2 {
            #expect(Darwin.kill(pid2, 0) != 0)
        }

        let logContent = try String(contentsOf: cfg.logFile, encoding: .utf8)
        #expect(logContent.contains("child-started-127.0.0.1"))
        #expect(logContent.contains("child-started-0.0.0.0"))
        #expect(logContent.contains("child-got-sigterm"))
    }

    @Test("Auto-restarts unexpected crash up to retry budget then enters failed state")
    func autoRestartsCrashAndRespectsRetryLimit() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("airdesk-crash-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: tmp) }

        let cfg = try makeTestConfig(root: tmp)
        let launchCounter = LockedCounter()

        let supervisor = BackendSupervisor(
            config: cfg,
            initialHost: "127.0.0.1",
            restartBackoffSeconds: 0.08,
            maxRetriesInWindow: 2,
            retryWindowSeconds: 60.0,
            gracefulShutdownTimeout: 1.0,
            runtimeResolver: { _, _, _ in URL(fileURLWithPath: "/bin/sh") },
            launchSpecBuilder: { cfg, _, host in
                _ = launchCounter.increment()
                return BackendLaunchSpec(
                    executableURL: URL(fileURLWithPath: "/bin/sh"),
                    arguments: ["-c", "exit 42"],
                    environment: BackendSupervisor.buildBackendEnvironment(config: cfg, host: host),
                    currentDirectoryURL: cfg.appPayloadDir
                )
            }
        )
        defer { supervisor.stop() }

        supervisor.start()

        let deadline = Date().addingTimeInterval(5.0)
        while Date() < deadline {
            if case .failed = supervisor.state {
                break
            }
            Thread.sleep(forTimeInterval: 0.05)
        }

        if case .failed = supervisor.state {
            // 1 initial launch + 2 retries = 3 total spawns before budget exhaustion
            #expect(launchCounter.value == 3)
        } else {
            Issue.record("Expected supervisor to enter .failed state after retry exhaustion, got \(supervisor.state)")
        }
    }

    @Test("Escalates to SIGKILL when child ignores SIGTERM")
    func escalatesToSigkillOnStubbornChild() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("airdesk-kill-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: tmp) }

        let cfg = try makeTestConfig(root: tmp)
        let supervisor = BackendSupervisor(
            config: cfg,
            initialHost: "127.0.0.1",
            gracefulShutdownTimeout: 0.3,
            runtimeResolver: { _, _, _ in URL(fileURLWithPath: "/bin/sh") },
            launchSpecBuilder: { cfg, _, host in
                BackendLaunchSpec(
                    executableURL: URL(fileURLWithPath: "/bin/sh"),
                    arguments: ["-c", "trap '' TERM; while true; do sleep 0.1; done"],
                    environment: BackendSupervisor.buildBackendEnvironment(config: cfg, host: host),
                    currentDirectoryURL: cfg.appPayloadDir
                )
            }
        )

        supervisor.start()
        let pid = try #require(waitForRunningPID(supervisor: supervisor, timeout: 3.0))

        // Give sh a brief moment to install trap '' TERM
        Thread.sleep(forTimeInterval: 0.15)

        supervisor.stop()
        #expect(supervisor.childPID == nil)
        #expect(Darwin.kill(pid, 0) != 0)
    }

    private func waitForRunningPID(supervisor: BackendSupervisor, timeout: TimeInterval) -> Int32? {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if let pid = supervisor.childPID {
                return pid
            }
            Thread.sleep(forTimeInterval: 0.03)
        }
        return nil
    }

    private func waitForDifferentRunningPID(
        supervisor: BackendSupervisor,
        previousPID: Int32?,
        timeout: TimeInterval
    ) -> Int32? {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if let pid = supervisor.childPID, pid != previousPID {
                return pid
            }
            Thread.sleep(forTimeInterval: 0.03)
        }
        return nil
    }
}

private final class LockedCounter: @unchecked Sendable {
    private let lock = NSLock()
    private var _value = 0

    var value: Int {
        lock.lock()
        defer { lock.unlock() }
        return _value
    }

    func increment() -> Int {
        lock.lock()
        defer { lock.unlock() }
        _value += 1
        return _value
    }
}
