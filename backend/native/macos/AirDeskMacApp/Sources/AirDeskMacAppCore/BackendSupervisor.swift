import Darwin
import Foundation

public final class AirDeskLogger: @unchecked Sendable {
    public static let defaultMaxLogBytes: UInt64 = 2 * 1024 * 1024

    public let logFileURL: URL
    public let maxLogBytes: UInt64

    private let lock = NSLock()
    private let formatter: ISO8601DateFormatter

    public init(logFileURL: URL, maxLogBytes: UInt64 = AirDeskLogger.defaultMaxLogBytes) {
        self.logFileURL = logFileURL
        self.maxLogBytes = maxLogBytes
        let fmt = ISO8601DateFormatter()
        fmt.formatOptions = [.withInternetDateTime]
        self.formatter = fmt
    }

    public func rotateIfNeeded() {
        lock.lock()
        defer { lock.unlock() }
        rotateIfNeededLocked()
    }

    public func log(_ message: String) {
        lock.lock()
        defer { lock.unlock() }
        ensureFileExistsLocked()
        rotateIfNeededLocked()
        let timestamp = formatter.string(from: Date())
        let line = "[\(timestamp)] [AirDesk] \(message)\n"
        guard let data = line.data(using: .utf8) else { return }
        if let handle = try? FileHandle(forWritingTo: logFileURL) {
            defer { try? handle.close() }
            _ = try? handle.seekToEnd()
            try? handle.write(contentsOf: data)
        }
    }

    public func openChildOutputHandle() throws -> FileHandle {
        lock.lock()
        defer { lock.unlock() }
        try ensureFileExistsThrowingLocked()
        rotateIfNeededLocked()
        let handle = try FileHandle(forUpdating: logFileURL)
        try handle.seekToEnd()
        return handle
    }

    private func ensureFileExistsLocked() {
        try? ensureFileExistsThrowingLocked()
    }

    private func ensureFileExistsThrowingLocked() throws {
        let fm = FileManager.default
        let dir = logFileURL.deletingLastPathComponent()
        try fm.createDirectory(at: dir, withIntermediateDirectories: true)
        if !fm.fileExists(atPath: logFileURL.path) {
            fm.createFile(atPath: logFileURL.path, contents: Data())
        }
    }

    private func rotateIfNeededLocked() {
        let fm = FileManager.default
        guard let attrs = try? fm.attributesOfItem(atPath: logFileURL.path),
              let size = attrs[.size] as? NSNumber
        else {
            return
        }
        if size.uint64Value > maxLogBytes {
            _ = Darwin.truncate(logFileURL.path, 0)
        }
    }
}

public struct BackendLaunchSpec: Equatable, Sendable {
    public let executableURL: URL
    public let arguments: [String]
    public let environment: [String: String]
    public let currentDirectoryURL: URL

    public init(
        executableURL: URL,
        arguments: [String],
        environment: [String: String],
        currentDirectoryURL: URL
    ) {
        self.executableURL = executableURL
        self.arguments = arguments
        self.environment = environment
        self.currentDirectoryURL = currentDirectoryURL
    }
}

public struct CrashRestartBudget: Sendable {
    public let maxRetriesInWindow: Int
    public let windowSeconds: TimeInterval
    private var crashTimestamps: [Date] = []

    public init(maxRetriesInWindow: Int = 3, windowSeconds: TimeInterval = 60.0) {
        self.maxRetriesInWindow = maxRetriesInWindow
        self.windowSeconds = windowSeconds
    }

    public mutating func recordCrashAndShouldRestart(at now: Date = Date()) -> Bool {
        let cutoff = now.addingTimeInterval(-windowSeconds)
        crashTimestamps.removeAll { $0 < cutoff }
        crashTimestamps.append(now)
        return crashTimestamps.count <= maxRetriesInWindow
    }

    public mutating func reset() {
        crashTimestamps.removeAll()
    }
}

public enum BackendSupervisorError: Error, CustomStringConvertible, Sendable {
    case missingLaunchScript(String)
    case missingRequirements(String)
    case runtimeBootstrapFailed(String)

    public var description: String {
        switch self {
        case let .missingLaunchScript(path):
            return "未找到启动脚本：\(path)"
        case let .missingRequirements(path):
            return "未找到依赖清单：\(path)"
        case let .runtimeBootstrapFailed(detail):
            return "Python 运行环境初始化失败：\(detail)"
        }
    }
}

public enum PythonRuntimeManager {
    public static let requiredModules = [
        "uvicorn",
        "fastapi",
        "httpx",
        "socksio",
        "psutil",
        "PIL",
    ]

    public static func verifyPythonImports(
        pythonURL: URL,
        environment: [String: String],
        timeout: TimeInterval = 15.0
    ) -> Bool {
        guard FileManager.default.isExecutableFile(atPath: pythonURL.path) else {
            return false
        }
        let importStatement = "import " + requiredModules.joined(separator: ", ")
        let result = runSyncCommand(
            executableURL: pythonURL,
            arguments: ["-B", "-c", importStatement],
            environment: environment,
            currentDirectoryURL: nil,
            timeout: timeout
        )
        return result.exitCode == 0
    }

    public static func ensureRuntime(
        config: AppConfig,
        logger: AirDeskLogger,
        baseEnvironment: [String: String] = ProcessInfo.processInfo.environment,
        onBootstrapStart: @Sendable () -> Void = {}
    ) throws -> URL {
        var env = baseEnvironment
        env["PATH"] = config.cleanPath
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"

        // 1. Primary internal-disk runtime venv: ~/Library/Application Support/AirDesk/venv/bin/python
        if verifyPythonImports(pythonURL: config.venvPython, environment: env) {
            return config.venvPython
        }

        // 2. Dev checkout fallback (only when running outside an .app bundle)
        if !config.runningInsideAppBundle {
            let devVenvPython = config.appPayloadDir.appendingPathComponent("backend/.venv/bin/python")
            if verifyPythonImports(pythonURL: devVenvPython, environment: env) {
                logger.log("Using development venv python at \(devVenvPython.path)")
                return devVenvPython
            }
        }

        // 3. Silent background bootstrap into internal-disk venvDir (never pops Terminal!)
        guard FileManager.default.fileExists(atPath: config.requirementsFile.path) else {
            throw BackendSupervisorError.missingRequirements(config.requirementsFile.path)
        }

        onBootstrapStart()
        logger.log("Python runtime missing or incomplete at \(config.venvPython.path); starting silent bootstrap...")

        try FileManager.default.createDirectory(at: config.dataDir, withIntermediateDirectories: true)

        var failureNotes: [String] = []

        if let uvBinary = findExecutable(named: "uv", inPath: config.cleanPath) {
            logger.log("Bootstrapping venv via uv (\(uvBinary.path))...")
            var venvResult = runSyncCommand(
                executableURL: uvBinary,
                arguments: ["venv", "--python", ">=3.11", config.venvDir.path],
                environment: env,
                currentDirectoryURL: config.dataDir,
                timeout: 180.0
            )
            if venvResult.exitCode != 0 {
                logger.log("uv venv --python >=3.11 exited \(venvResult.exitCode), retrying plain uv venv...")
                venvResult = runSyncCommand(
                    executableURL: uvBinary,
                    arguments: ["venv", config.venvDir.path],
                    environment: env,
                    currentDirectoryURL: config.dataDir,
                    timeout: 180.0
                )
            }
            if venvResult.exitCode == 0 {
                logger.log("Installing backend requirements via uv pip...")
                let installResult = runSyncCommand(
                    executableURL: uvBinary,
                    arguments: [
                        "pip", "install",
                        "--python", config.venvPython.path,
                        "-r", config.requirementsFile.path,
                    ],
                    environment: env,
                    currentDirectoryURL: config.dataDir,
                    timeout: 600.0
                )
                if installResult.exitCode == 0,
                   verifyPythonImports(pythonURL: config.venvPython, environment: env)
                {
                    logger.log("Python runtime bootstrap succeeded via uv.")
                    return config.venvPython
                }
                let tail = installResult.combinedTail
                logger.log("uv pip install failed (exit=\(installResult.exitCode)): \(tail)")
                failureNotes.append("uv pip exit=\(installResult.exitCode)")
            } else {
                let tail = venvResult.combinedTail
                logger.log("uv venv failed (exit=\(venvResult.exitCode)): \(tail)")
                failureNotes.append("uv venv exit=\(venvResult.exitCode)")
            }
        }

        if let hostPython = findPython311OrNewer(inPath: config.cleanPath, environment: env) {
            logger.log("Bootstrapping venv via \(hostPython.path)...")
            let venvResult = runSyncCommand(
                executableURL: hostPython,
                arguments: ["-m", "venv", config.venvDir.path],
                environment: env,
                currentDirectoryURL: config.dataDir,
                timeout: 120.0
            )
            if venvResult.exitCode == 0 {
                logger.log("Installing backend requirements via pip...")
                let installResult = runSyncCommand(
                    executableURL: config.venvPython,
                    arguments: ["-m", "pip", "install", "-r", config.requirementsFile.path],
                    environment: env,
                    currentDirectoryURL: config.dataDir,
                    timeout: 600.0
                )
                if installResult.exitCode == 0,
                   verifyPythonImports(pythonURL: config.venvPython, environment: env)
                {
                    logger.log("Python runtime bootstrap succeeded via \(hostPython.lastPathComponent).")
                    return config.venvPython
                }
                let tail = installResult.combinedTail
                logger.log("pip install failed (exit=\(installResult.exitCode)): \(tail)")
                failureNotes.append("pip exit=\(installResult.exitCode)")
            } else {
                let tail = venvResult.combinedTail
                logger.log("python -m venv failed (exit=\(venvResult.exitCode)): \(tail)")
                failureNotes.append("venv exit=\(venvResult.exitCode)")
            }
        } else {
            failureNotes.append("未找到 Python 3.11+ 或 uv")
        }

        let summary = failureNotes.isEmpty ? "未知错误" : failureNotes.joined(separator: "; ")
        throw BackendSupervisorError.runtimeBootstrapFailed(summary)
    }

    public static func findExecutable(named name: String, inPath pathEnv: String) -> URL? {
        let fm = FileManager.default
        for dir in pathEnv.split(separator: ":") where !dir.isEmpty {
            let candidate = URL(fileURLWithPath: String(dir), isDirectory: true)
                .appendingPathComponent(name, isDirectory: false)
            if fm.isExecutableFile(atPath: candidate.path) {
                return candidate
            }
        }
        return nil
    }

    public static func findPython311OrNewer(inPath pathEnv: String, environment: [String: String]) -> URL? {
        let candidateDirs = pathEnv.split(separator: ":").map(String.init) + [
            "/Library/Frameworks/Python.framework/Versions/Current/bin",
        ]
        let names = ["python3.14", "python3.13", "python3.12", "python3.11", "python3"]
        let fm = FileManager.default
        var checked = Set<String>()

        for dir in candidateDirs where !dir.isEmpty {
            for name in names {
                let url = URL(fileURLWithPath: dir, isDirectory: true)
                    .appendingPathComponent(name, isDirectory: false)
                let resolvedPath = url.resolvingSymlinksInPath().path
                if checked.contains(resolvedPath) { continue }
                guard fm.isExecutableFile(atPath: url.path) else { continue }
                checked.insert(resolvedPath)

                let probe = runSyncCommand(
                    executableURL: url,
                    arguments: ["-c", "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"],
                    environment: environment,
                    currentDirectoryURL: nil,
                    timeout: 5.0
                )
                if probe.exitCode == 0 {
                    return url
                }
            }
        }
        return nil
    }

    public struct CommandOutput: Sendable {
        public let exitCode: Int32
        public let output: String

        public var combinedTail: String {
            let trimmed = output.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.count <= 320 { return trimmed }
            return String(trimmed.suffix(320))
        }
    }

    public static func runSyncCommand(
        executableURL: URL,
        arguments: [String],
        environment: [String: String],
        currentDirectoryURL: URL?,
        timeout: TimeInterval
    ) -> CommandOutput {
        let process = Process()
        process.executableURL = executableURL
        process.arguments = arguments
        process.environment = environment
        if let cwd = currentDirectoryURL {
            process.currentDirectoryURL = cwd
        }
        process.standardInput = FileHandle.nullDevice

        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe

        do {
            try process.run()
        } catch {
            return CommandOutput(exitCode: -1, output: error.localizedDescription)
        }

        let outputBuffer = LockedDataBuffer()
        let readGroup = DispatchGroup()
        readGroup.enter()
        DispatchQueue.global(qos: .utility).async {
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            outputBuffer.set(data)
            readGroup.leave()
        }

        let deadline = Date().addingTimeInterval(timeout)
        while process.isRunning && Date() < deadline {
            Thread.sleep(forTimeInterval: 0.05)
        }
        if process.isRunning {
            process.terminate()
            let killDeadline = Date().addingTimeInterval(1.0)
            while process.isRunning && Date() < killDeadline {
                Thread.sleep(forTimeInterval: 0.05)
            }
            if process.isRunning {
                Darwin.kill(process.processIdentifier, SIGKILL)
            }
        }
        process.waitUntilExit()
        _ = readGroup.wait(timeout: .now() + 2.0)

        let text = String(data: outputBuffer.get(), encoding: .utf8) ?? ""
        return CommandOutput(exitCode: process.terminationStatus, output: text)
    }
}

private final class LockedDataBuffer: @unchecked Sendable {
    private let lock = NSLock()
    private var data = Data()

    func set(_ newData: Data) {
        lock.lock()
        data = newData
        lock.unlock()
    }

    func get() -> Data {
        lock.lock()
        defer { lock.unlock() }
        return data
    }
}

public final class BackendSupervisor: @unchecked Sendable {
    public typealias RuntimeResolver = @Sendable (AppConfig, AirDeskLogger, @escaping @Sendable () -> Void) throws -> URL
    public typealias LaunchSpecBuilder = @Sendable (AppConfig, URL, String) -> BackendLaunchSpec
    public typealias StateHandler = @Sendable (BackendLifecycleState) -> Void

    public let config: AppConfig
    public let logger: AirDeskLogger
    public let restartBackoffSeconds: TimeInterval
    public let gracefulShutdownTimeout: TimeInterval

    private let runtimeResolver: RuntimeResolver
    private let launchSpecBuilder: LaunchSpecBuilder

    private let supervisorQueue = DispatchQueue(label: "com.airdesk.companion.backend-supervisor")
    private let stateLock = NSLock()

    private var _state: BackendLifecycleState = .idle
    private var _stateHandler: StateHandler?
    private var _currentHost: String
    private var _resolvedPython: URL?
    private var currentProcess: Process?
    private var currentGeneration: UInt64 = 0
    private var isStopping: Bool = false
    private var pendingRestartWorkItem: DispatchWorkItem?
    private var restartBudget: CrashRestartBudget

    public init(
        config: AppConfig,
        initialHost: String? = nil,
        logger: AirDeskLogger? = nil,
        restartBackoffSeconds: TimeInterval = 3.0,
        maxRetriesInWindow: Int = 3,
        retryWindowSeconds: TimeInterval = 60.0,
        gracefulShutdownTimeout: TimeInterval = 5.0,
        runtimeResolver: RuntimeResolver? = nil,
        launchSpecBuilder: LaunchSpecBuilder? = nil
    ) {
        self.config = config
        self.logger = logger ?? AirDeskLogger(logFileURL: config.logFile)
        self.restartBackoffSeconds = restartBackoffSeconds
        self.gracefulShutdownTimeout = gracefulShutdownTimeout
        self.restartBudget = CrashRestartBudget(
            maxRetriesInWindow: maxRetriesInWindow,
            windowSeconds: retryWindowSeconds
        )
        let settings = config.settingsStore.read()
        self._currentHost = initialHost ?? config.resolvedHost(settings: settings)

        self.runtimeResolver = runtimeResolver ?? { cfg, log, onBootstrap in
            try PythonRuntimeManager.ensureRuntime(
                config: cfg,
                logger: log,
                onBootstrapStart: onBootstrap
            )
        }
        self.launchSpecBuilder = launchSpecBuilder ?? { cfg, py, host in
            BackendSupervisor.defaultLaunchSpec(config: cfg, pythonExecutable: py, host: host)
        }
    }

    public var state: BackendLifecycleState {
        stateLock.lock()
        defer { stateLock.unlock() }
        return _state
    }

    public var currentHost: String {
        stateLock.lock()
        defer { stateLock.unlock() }
        return _currentHost
    }

    public var childPID: Int32? {
        stateLock.lock()
        defer { stateLock.unlock() }
        guard let proc = currentProcess, proc.isRunning else { return nil }
        return proc.processIdentifier
    }

    public var resolvedPythonExecutable: URL? {
        stateLock.lock()
        defer { stateLock.unlock() }
        return _resolvedPython
    }

    public func setStateHandler(_ handler: StateHandler?) {
        stateLock.lock()
        _stateHandler = handler
        stateLock.unlock()
    }

    public static func defaultLaunchSpec(
        config: AppConfig,
        pythonExecutable: URL,
        host: String,
        baseEnvironment: [String: String] = ProcessInfo.processInfo.environment
    ) -> BackendLaunchSpec {
        var args = [
            "-B",
            "-u",
            config.launchScript.path,
            "--port", "\(config.port)",
            "--host", host,
            "--skip-adb",
            "--quiet",
        ]
        if config.noEco {
            args.append("--no-eco")
        }

        let env = buildBackendEnvironment(config: config, host: host, baseEnvironment: baseEnvironment)

        return BackendLaunchSpec(
            executableURL: pythonExecutable,
            arguments: args,
            environment: env,
            currentDirectoryURL: config.appPayloadDir
        )
    }

    public static func buildBackendEnvironment(
        config: AppConfig,
        host: String,
        baseEnvironment: [String: String] = ProcessInfo.processInfo.environment
    ) -> [String: String] {
        var env = baseEnvironment
        env["AIRDESK_DATA_DIR"] = config.dataDir.path
        env["AIRDESK_LOG_FILE"] = config.logFile.path
        env["AIRDESK_FRONTEND_DIST"] = config.frontendDistDir.path
        env["AIRDESK_PORT"] = "\(config.port)"
        env["AIRDESK_HOST"] = host
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PATH"] = config.cleanPath
        if let bridge = config.existingAwdlBridgeBinary() {
            env["AIRDESK_AWDL_BRIDGE_BIN"] = bridge.path
        } else {
            env.removeValue(forKey: "AIRDESK_AWDL_BRIDGE_BIN")
        }
        return env
    }

    public func start(host: String? = nil) {
        supervisorQueue.async { [weak self] in
            guard let self else { return }
            self.startLocked(host: host, resetBudget: true)
        }
    }

    public func restart(host: String? = nil) {
        supervisorQueue.async { [weak self] in
            guard let self else { return }
            self.transition(to: .restarting)
            self.terminateCurrentChild(reason: "restart")
            self.startLocked(host: host, resetBudget: true)
        }
    }

    /// Checks whether the managed backend process is alive (e.g. after system wake) and restarts it if not.
    public func ensureAlive() {
        supervisorQueue.async { [weak self] in
            guard let self else { return }
            let shouldLaunch: Bool = self.withStateLock {
                if self.isStopping { return false }
                if let proc = self.currentProcess, proc.isRunning { return false }
                if self.pendingRestartWorkItem != nil { return false }
                return true
            }
            if shouldLaunch {
                self.logger.log("Backend not running during health/wake check; restarting...")
                self.startLocked(host: nil, resetBudget: false)
            }
        }
    }

    /// Synchronously stops the managed backend child process (SIGTERM, wait up to 5s, then SIGKILL)
    /// ensuring zero orphan Python or AWDL processes survive app exit or system logout.
    public func stop() {
        withStateLock {
            isStopping = true
            pendingRestartWorkItem?.cancel()
            pendingRestartWorkItem = nil
            currentGeneration &+= 1
        }
        transition(to: .stopping)
        terminateCurrentChild(reason: "stop")
        transition(to: .idle)
    }

    private func startLocked(host: String?, resetBudget: Bool) {
        let targetHost: String = withStateLock {
            isStopping = false
            pendingRestartWorkItem?.cancel()
            pendingRestartWorkItem = nil
            if let host, !host.isEmpty {
                _currentHost = host
            }
            if resetBudget {
                restartBudget.reset()
            }
            return _currentHost
        }

        if let existing = withStateLock({ currentProcess }), existing.isRunning {
            return
        }

        transition(to: .starting)

        let pythonURL: URL
        do {
            pythonURL = try runtimeResolver(config, logger) { [weak self] in
                self?.transition(to: .bootstrapping)
            }
        } catch {
            let msg = "\(error)"
            logger.log("Runtime preparation failed: \(msg)")
            transition(to: .failed(msg))
            return
        }

        if withStateLock({ isStopping }) {
            return
        }

        withStateLock {
            _resolvedPython = pythonURL
        }

        let spec = launchSpecBuilder(config, pythonURL, targetHost)
        launchChild(spec: spec)
    }

    private func launchChild(spec: BackendLaunchSpec) {
        let childLogHandle: FileHandle
        do {
            childLogHandle = try logger.openChildOutputHandle()
        } catch {
            let msg = "无法打开日志文件：\(error.localizedDescription)"
            logger.log(msg)
            transition(to: .failed(msg))
            return
        }

        let process = Process()
        process.executableURL = spec.executableURL
        process.arguments = spec.arguments
        process.environment = spec.environment
        process.currentDirectoryURL = spec.currentDirectoryURL
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = childLogHandle
        process.standardError = childLogHandle

        let generation: UInt64 = withStateLock {
            currentGeneration &+= 1
            return currentGeneration
        }

        process.terminationHandler = { [weak self] exitedProc in
            guard let self else { return }
            self.handleChildTermination(
                generation: generation,
                exitCode: exitedProc.terminationStatus,
                reason: exitedProc.terminationReason
            )
        }

        do {
            try process.run()
        } catch {
            try? childLogHandle.close()
            let msg = "启动后端进程失败：\(error.localizedDescription)"
            logger.log(msg)
            transition(to: .failed(msg))
            return
        }

        // Child inherited duplicated fds for stdout/stderr; close parent's handle to prevent fd leaks.
        try? childLogHandle.close()

        let pid = process.processIdentifier
        let stoppedDuringSpawn: Bool = withStateLock {
            if isStopping {
                return true
            }
            currentProcess = process
            return false
        }
        if stoppedDuringSpawn {
            _ = Darwin.kill(pid, SIGTERM)
            let deadline = Date().addingTimeInterval(min(gracefulShutdownTimeout, 2.0))
            while process.isRunning && Date() < deadline {
                Thread.sleep(forTimeInterval: 0.05)
            }
            if process.isRunning {
                _ = Darwin.kill(pid, SIGKILL)
            }
            process.waitUntilExit()
            return
        }

        logger.log("Launched backend pid=\(pid) host=\(currentHost) port=\(config.port) cmd=\(spec.executableURL.lastPathComponent)")
        transition(to: .running(pid: pid))
    }

    private func handleChildTermination(
        generation: UInt64,
        exitCode: Int32,
        reason: Process.TerminationReason
    ) {
        supervisorQueue.async { [weak self] in
            guard let self else { return }
            let decision: (ignore: Bool, shouldRestart: Bool) = self.withStateLock {
                if self.isStopping || generation != self.currentGeneration {
                    return (true, false)
                }
                self.currentProcess = nil
                let allowRestart = self.restartBudget.recordCrashAndShouldRestart()
                return (false, allowRestart)
            }

            if decision.ignore {
                return
            }

            let reasonText = reason == .uncaughtSignal ? "signal" : "exit"
            self.logger.log("Backend exited unexpectedly (\(reasonText)=\(exitCode)).")

            guard decision.shouldRestart else {
                self.logger.log("Exceeded max backend restart retries within window; halting auto-restart.")
                self.transition(to: .failed("后端连续异常退出，请查看日志"))
                return
            }

            self.transition(to: .restarting)
            self.logger.log("Scheduling backend auto-restart in \(self.restartBackoffSeconds)s...")

            let workItem = DispatchWorkItem { [weak self] in
                guard let self else { return }
                let cancelled = self.withStateLock { () -> Bool in
                    self.pendingRestartWorkItem = nil
                    return self.isStopping
                }
                if !cancelled {
                    self.startLocked(host: nil, resetBudget: false)
                }
            }
            self.withStateLock {
                self.pendingRestartWorkItem?.cancel()
                self.pendingRestartWorkItem = workItem
            }
            self.supervisorQueue.asyncAfter(deadline: .now() + self.restartBackoffSeconds, execute: workItem)
        }
    }

    private func terminateCurrentChild(reason: String) {
        let processToStop: Process? = withStateLock {
            pendingRestartWorkItem?.cancel()
            pendingRestartWorkItem = nil
            currentGeneration &+= 1
            let proc = currentProcess
            currentProcess = nil
            return proc
        }

        guard let proc = processToStop else { return }
        let pid = proc.processIdentifier
        guard proc.isRunning else {
            proc.waitUntilExit()
            return
        }

        logger.log("Stopping backend pid=\(pid) (reason=\(reason)) via SIGTERM...")
        _ = Darwin.kill(pid, SIGTERM)

        let deadline = Date().addingTimeInterval(gracefulShutdownTimeout)
        while proc.isRunning && Date() < deadline {
            Thread.sleep(forTimeInterval: 0.05)
        }

        if proc.isRunning {
            let grandchildren = Self.directChildPIDs(of: pid)
            logger.log("Backend pid=\(pid) did not exit within \(gracefulShutdownTimeout)s; sending SIGKILL (children=\(grandchildren))...")
            for childPID in grandchildren {
                _ = Darwin.kill(childPID, SIGKILL)
            }
            _ = Darwin.kill(pid, SIGKILL)
        }

        proc.waitUntilExit()
        logger.log("Backend pid=\(pid) terminated (status=\(proc.terminationStatus)).")
    }

    private func transition(to newState: BackendLifecycleState) {
        let handler: StateHandler? = withStateLock {
            _state = newState
            return _stateHandler
        }
        handler?(newState)
    }

    private func withStateLock<T>(_ body: () -> T) -> T {
        stateLock.lock()
        defer { stateLock.unlock() }
        return body()
    }

    private static func directChildPIDs(of parentPID: Int32) -> [Int32] {
        let maxCount = 64
        var buffer = [Int32](repeating: 0, count: maxCount)
        let bytes = Int32(MemoryLayout<Int32>.stride * maxCount)
        let count = Darwin.proc_listchildpids(parentPID, &buffer, bytes)
        guard count > 0 else { return [] }
        let limit = min(Int(count), maxCount)
        return buffer.prefix(limit).filter { $0 > 0 }
    }
}
