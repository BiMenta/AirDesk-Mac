import CoreFoundation
import Darwin
import Foundation

public enum AtomicFileWriter {
    public static func write(_ data: Data, to targetURL: URL) throws {
        let fm = FileManager.default
        let parentDir = targetURL.deletingLastPathComponent()
        try fm.createDirectory(at: parentDir, withIntermediateDirectories: true)

        let tmpName = ".\(targetURL.lastPathComponent).\(UUID().uuidString).tmp"
        let tmpURL = parentDir.appendingPathComponent(tmpName)

        let fd = Darwin.open(tmpURL.path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0o644)
        guard fd >= 0 else {
            throw NSError(
                domain: NSPOSIXErrorDomain,
                code: Int(errno),
                userInfo: [NSLocalizedDescriptionKey: "Failed to create temporary file at \(tmpURL.path)"]
            )
        }

        var cleanupTemp = true
        defer {
            if cleanupTemp {
                Darwin.unlink(tmpURL.path)
            }
        }

        do {
            try data.withUnsafeBytes { rawBuffer in
                guard let base = rawBuffer.baseAddress else { return }
                var written = 0
                while written < rawBuffer.count {
                    let count = Darwin.write(fd, base.advanced(by: written), rawBuffer.count - written)
                    if count < 0 {
                        if errno == EINTR { continue }
                        throw NSError(
                            domain: NSPOSIXErrorDomain,
                            code: Int(errno),
                            userInfo: [NSLocalizedDescriptionKey: "Failed to write temporary file at \(tmpURL.path)"]
                        )
                    }
                    written += count
                }
            }

            if Darwin.fsync(fd) != 0 {
                throw NSError(
                    domain: NSPOSIXErrorDomain,
                    code: Int(errno),
                    userInfo: [NSLocalizedDescriptionKey: "Failed to fsync temporary file at \(tmpURL.path)"]
                )
            }
        } catch {
            Darwin.close(fd)
            throw error
        }

        if Darwin.close(fd) != 0 {
            throw NSError(
                domain: NSPOSIXErrorDomain,
                code: Int(errno),
                userInfo: [NSLocalizedDescriptionKey: "Failed to close temporary file at \(tmpURL.path)"]
            )
        }

        if Darwin.rename(tmpURL.path, targetURL.path) != 0 {
            throw NSError(
                domain: NSPOSIXErrorDomain,
                code: Int(errno),
                userInfo: [NSLocalizedDescriptionKey: "Failed to rename \(tmpURL.path) to \(targetURL.path)"]
            )
        }
        cleanupTemp = false
    }
}

public struct AppSettings: Equatable, Sendable {
    public var lanEnabled: Bool
    public var aiNotificationsEnabled: Bool

    public init(lanEnabled: Bool = true, aiNotificationsEnabled: Bool = true) {
        self.lanEnabled = lanEnabled
        self.aiNotificationsEnabled = aiNotificationsEnabled
    }
}

public struct SettingsStore: Sendable {
    public static let lanEnabledKey = "lan_enabled"
    public static let aiNotificationsEnabledKey = "ai_notifications_enabled"

    public let fileURL: URL

    public init(fileURL: URL) {
        self.fileURL = fileURL
    }

    public func readRawDictionary() -> [String: Any] {
        guard let data = try? Data(contentsOf: fileURL),
              let object = try? JSONSerialization.jsonObject(with: data, options: []),
              let dict = object as? [String: Any]
        else {
            return [:]
        }
        return dict
    }

    public func read() -> AppSettings {
        let dict = readRawDictionary()
        let lanEnabled = Self.strictBool(from: dict[Self.lanEnabledKey]) ?? true
        let aiNotifications = Self.strictBool(from: dict[Self.aiNotificationsEnabledKey]) ?? true
        return AppSettings(lanEnabled: lanEnabled, aiNotificationsEnabled: aiNotifications)
    }

    public func setLanEnabled(_ enabled: Bool) throws {
        try update { dict in
            dict[Self.lanEnabledKey] = enabled
        }
    }

    public func setAINotificationsEnabled(_ enabled: Bool) throws {
        try update { dict in
            dict[Self.aiNotificationsEnabledKey] = enabled
        }
    }

    public func update(_ transform: (inout [String: Any]) -> Void) throws {
        var dict = readRawDictionary()
        transform(&dict)
        let data = try JSONSerialization.data(
            withJSONObject: dict,
            options: [.sortedKeys, .withoutEscapingSlashes]
        )
        try AtomicFileWriter.write(data, to: fileURL)
    }

    private static func strictBool(from value: Any?) -> Bool? {
        guard let value else { return nil }
        let cfValue = value as CFTypeRef
        guard CFGetTypeID(cfValue) == CFBooleanGetTypeID() else {
            return nil
        }
        return value as? Bool
    }
}

public enum AppConfigError: Error, Equatable, CustomStringConvertible {
    case invalidPort(String)
    case missingOptionValue(String)

    public var description: String {
        switch self {
        case let .invalidPort(raw):
            return "Invalid port value '\(raw)' (expected 1...65535)"
        case let .missingOptionValue(flag):
            return "Missing value for CLI option '\(flag)'"
        }
    }
}

public struct AppConfig: Equatable, Sendable {
    public static let defaultPort: Int = 18720
    public static let bundleIdentifier: String = "com.airdesk.companion"

    public let appPayloadDir: URL
    public let awdlBridgeBinary: URL
    public let dataDir: URL
    public let venvDir: URL
    public let logFile: URL
    public let lockFile: URL
    public let settingsFile: URL
    public let port: Int
    public let hostOverride: String?
    public let noEco: Bool
    public let openBrowserOnStart: Bool
    public let runningInsideAppBundle: Bool
    public let homeDirectory: String

    public init(
        appPayloadDir: URL,
        awdlBridgeBinary: URL,
        dataDir: URL,
        venvDir: URL,
        logFile: URL,
        lockFile: URL,
        settingsFile: URL,
        port: Int = AppConfig.defaultPort,
        hostOverride: String? = nil,
        noEco: Bool = false,
        openBrowserOnStart: Bool = false,
        runningInsideAppBundle: Bool = false,
        homeDirectory: String = NSHomeDirectory()
    ) {
        self.appPayloadDir = appPayloadDir
        self.awdlBridgeBinary = awdlBridgeBinary
        self.dataDir = dataDir
        self.venvDir = venvDir
        self.logFile = logFile
        self.lockFile = lockFile
        self.settingsFile = settingsFile
        self.port = port
        self.hostOverride = hostOverride
        self.noEco = noEco
        self.openBrowserOnStart = openBrowserOnStart
        self.runningInsideAppBundle = runningInsideAppBundle
        self.homeDirectory = homeDirectory
    }

    public var venvPython: URL {
        venvDir.appendingPathComponent("bin/python")
    }

    public var launchScript: URL {
        appPayloadDir.appendingPathComponent("scripts/launch_airdesk.py")
    }

    public var frontendDistDir: URL {
        appPayloadDir.appendingPathComponent("frontend/dist", isDirectory: true)
    }

    public var requirementsFile: URL {
        appPayloadDir.appendingPathComponent("backend/requirements.txt")
    }

    public var settingsStore: SettingsStore {
        SettingsStore(fileURL: settingsFile)
    }

    public var cleanPath: String {
        "\(homeDirectory)/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    }

    public var localURL: URL {
        URL(string: "http://127.0.0.1:\(port)")!
    }

    public var pairURL: URL {
        URL(string: "http://127.0.0.1:\(port)/pair")!
    }

    public func resolvedHost(settings: AppSettings) -> String {
        if let override = hostOverride, !override.isEmpty {
            return override
        }
        return settings.lanEnabled ? "0.0.0.0" : "127.0.0.1"
    }

    public func existingAwdlBridgeBinary(fileManager: FileManager = .default) -> URL? {
        if fileManager.isExecutableFile(atPath: awdlBridgeBinary.path) {
            return awdlBridgeBinary
        }
        guard !runningInsideAppBundle else {
            return nil
        }
        let devCandidates = [
            appPayloadDir.appendingPathComponent("backend/native/macos/AirDeskBridge/.build/release/airdesk-awdl-bridge"),
            appPayloadDir.appendingPathComponent("backend/native/macos/AirDeskBridge/.build/debug/airdesk-awdl-bridge"),
        ]
        return devCandidates.first { fileManager.isExecutableFile(atPath: $0.path) }
    }

    public static func resolve(
        arguments: [String] = ProcessInfo.processInfo.arguments,
        environment: [String: String] = ProcessInfo.processInfo.environment,
        bundleResourceURL: URL? = Bundle.main.resourceURL,
        bundleURL: URL = Bundle.main.bundleURL,
        executableURL: URL? = Bundle.main.executableURL,
        currentDirectoryURL: URL = URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true),
        homeDirectory: String = NSHomeDirectory(),
        fileManager: FileManager = .default
    ) throws -> AppConfig {
        let parsed = try parseCLI(arguments: arguments)

        let port: Int
        if let cliPort = parsed.port {
            port = cliPort
        } else if let rawEnvPort = environment["AIRDESK_PORT"]?.trimmingCharacters(in: .whitespacesAndNewlines),
                  !rawEnvPort.isEmpty,
                  let envPort = Int(rawEnvPort),
                  (1...65535).contains(envPort)
        {
            port = envPort
        } else {
            port = Self.defaultPort
        }

        let hostOverride: String?
        if parsed.localOnly {
            hostOverride = "127.0.0.1"
        } else if parsed.lan {
            hostOverride = "0.0.0.0"
        } else if let cliHost = parsed.host, !cliHost.isEmpty {
            hostOverride = cliHost
        } else if let envHost = environment["AIRDESK_HOST"]?.trimmingCharacters(in: .whitespacesAndNewlines),
                  !envHost.isEmpty
        {
            hostOverride = envHost
        } else {
            hostOverride = nil
        }

        let insideAppBundle = bundleURL.pathExtension.lowercased() == "app"

        let dataDir: URL
        if let envDataDir = environment["AIRDESK_DATA_DIR"]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !envDataDir.isEmpty
        {
            dataDir = expandTilde(envDataDir, homeDirectory: homeDirectory)
        } else {
            dataDir = URL(fileURLWithPath: homeDirectory, isDirectory: true)
                .appendingPathComponent("Library/Application Support/AirDesk", isDirectory: true)
        }

        let venvDir = dataDir.appendingPathComponent("venv", isDirectory: true)

        let logFile: URL
        if let envLog = environment["AIRDESK_LOG_FILE"]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !envLog.isEmpty
        {
            logFile = expandTilde(envLog, homeDirectory: homeDirectory)
        } else {
            logFile = URL(fileURLWithPath: homeDirectory, isDirectory: true)
                .appendingPathComponent("Library/Logs/AirDesk/airdesk.log", isDirectory: false)
        }

        let lockFile = dataDir.appendingPathComponent("airdesk_\(port).lock", isDirectory: false)
        let settingsFile = dataDir.appendingPathComponent("settings.json", isDirectory: false)

        let appPayloadDir = resolveAppPayloadDir(
            environment: environment,
            bundleResourceURL: bundleResourceURL,
            executableURL: executableURL,
            currentDirectoryURL: currentDirectoryURL,
            homeDirectory: homeDirectory,
            fileManager: fileManager
        )

        let awdlBridgeBinary = resolveAwdlBridgeBinary(
            environment: environment,
            bundleResourceURL: bundleResourceURL,
            appPayloadDir: appPayloadDir,
            insideAppBundle: insideAppBundle,
            homeDirectory: homeDirectory,
            fileManager: fileManager
        )

        return AppConfig(
            appPayloadDir: appPayloadDir,
            awdlBridgeBinary: awdlBridgeBinary,
            dataDir: dataDir,
            venvDir: venvDir,
            logFile: logFile,
            lockFile: lockFile,
            settingsFile: settingsFile,
            port: port,
            hostOverride: hostOverride,
            noEco: parsed.noEco,
            openBrowserOnStart: parsed.openBrowser,
            runningInsideAppBundle: insideAppBundle,
            homeDirectory: homeDirectory
        )
    }

    private struct ParsedCLI {
        var port: Int?
        var host: String?
        var lan: Bool = false
        var localOnly: Bool = false
        var noEco: Bool = false
        var openBrowser: Bool = false
    }

    private static func parseCLI(arguments: [String]) throws -> ParsedCLI {
        var result = ParsedCLI()
        var idx = 1
        while idx < arguments.count {
            let arg = arguments[idx]
            if arg == "--port" {
                guard idx + 1 < arguments.count else {
                    throw AppConfigError.missingOptionValue("--port")
                }
                result.port = try parsePort(arguments[idx + 1])
                idx += 2
            } else if arg.hasPrefix("--port=") {
                let raw = String(arg.dropFirst("--port=".count))
                result.port = try parsePort(raw)
                idx += 1
            } else if arg == "--host" {
                guard idx + 1 < arguments.count else {
                    throw AppConfigError.missingOptionValue("--host")
                }
                result.host = arguments[idx + 1].trimmingCharacters(in: .whitespacesAndNewlines)
                idx += 2
            } else if arg.hasPrefix("--host=") {
                result.host = String(arg.dropFirst("--host=".count)).trimmingCharacters(in: .whitespacesAndNewlines)
                idx += 1
            } else if arg == "--lan" {
                result.lan = true
                idx += 1
            } else if arg == "--local-only" {
                result.localOnly = true
                idx += 1
            } else if arg == "--no-eco" {
                result.noEco = true
                idx += 1
            } else if arg == "--open-browser" {
                result.openBrowser = true
                idx += 1
            } else {
                // Ignore LaunchServices flags (e.g. -psn_0_12345) or unrecognized flags gracefully.
                idx += 1
            }
        }
        return result
    }

    private static func parsePort(_ raw: String) throws -> Int {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let value = Int(trimmed), (1...65535).contains(value) else {
            throw AppConfigError.invalidPort(raw)
        }
        return value
    }

    private static func expandTilde(_ raw: String, homeDirectory: String) -> URL {
        if raw == "~" {
            return URL(fileURLWithPath: homeDirectory)
        }
        if raw.hasPrefix("~/") {
            let suffix = String(raw.dropFirst(2))
            return URL(fileURLWithPath: homeDirectory).appendingPathComponent(suffix)
        }
        return URL(fileURLWithPath: raw)
    }

    private static func resolveAppPayloadDir(
        environment: [String: String],
        bundleResourceURL: URL?,
        executableURL: URL?,
        currentDirectoryURL: URL,
        homeDirectory: String,
        fileManager: FileManager
    ) -> URL {
        if let envDir = environment["AIRDESK_APP_DIR"]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !envDir.isEmpty
        {
            return expandTilde(envDir, homeDirectory: homeDirectory)
        }

        if let resourceURL = bundleResourceURL {
            let bundledAppDir = resourceURL.appendingPathComponent("app", isDirectory: true)
            if isPayloadRoot(bundledAppDir, fileManager: fileManager) {
                return bundledAppDir
            }
        }

        // Dev fallback: walk upward from executable location and current working directory.
        let searchSeeds: [URL] = [
            executableURL?.deletingLastPathComponent(),
            currentDirectoryURL,
        ].compactMap { $0 }

        for seed in searchSeeds {
            if let found = findPayloadRootUpward(from: seed, fileManager: fileManager) {
                return found
            }
        }

        if let resourceURL = bundleResourceURL {
            return resourceURL.appendingPathComponent("app", isDirectory: true)
        }
        return currentDirectoryURL
    }

    private static func isPayloadRoot(_ url: URL, fileManager: FileManager) -> Bool {
        let launchScript = url.appendingPathComponent("scripts/launch_airdesk.py").path
        let backendMain = url.appendingPathComponent("backend/main.py").path
        return fileManager.fileExists(atPath: launchScript) && fileManager.fileExists(atPath: backendMain)
    }

    private static func findPayloadRootUpward(from startDir: URL, fileManager: FileManager) -> URL? {
        var cursor = startDir.standardizedFileURL
        for _ in 0..<10 {
            if isPayloadRoot(cursor, fileManager: fileManager) {
                return cursor
            }
            let parent = cursor.deletingLastPathComponent()
            if parent.path == cursor.path {
                break
            }
            cursor = parent
        }
        return nil
    }

    private static func resolveAwdlBridgeBinary(
        environment: [String: String],
        bundleResourceURL: URL?,
        appPayloadDir: URL,
        insideAppBundle: Bool,
        homeDirectory: String,
        fileManager: FileManager
    ) -> URL {
        if let envBin = environment["AIRDESK_AWDL_BRIDGE_BIN"]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !envBin.isEmpty
        {
            return expandTilde(envBin, homeDirectory: homeDirectory)
        }

        if let resourceURL = bundleResourceURL {
            let bundledBin = resourceURL.appendingPathComponent("bin/airdesk-awdl-bridge", isDirectory: false)
            if insideAppBundle || fileManager.fileExists(atPath: bundledBin.path) {
                return bundledBin
            }
        }

        let devRelease = appPayloadDir.appendingPathComponent(
            "backend/native/macos/AirDeskBridge/.build/release/airdesk-awdl-bridge"
        )
        if fileManager.isExecutableFile(atPath: devRelease.path) {
            return devRelease
        }
        let devDebug = appPayloadDir.appendingPathComponent(
            "backend/native/macos/AirDeskBridge/.build/debug/airdesk-awdl-bridge"
        )
        if fileManager.isExecutableFile(atPath: devDebug.path) {
            return devDebug
        }
        if let resourceURL = bundleResourceURL {
            return resourceURL.appendingPathComponent("bin/airdesk-awdl-bridge", isDirectory: false)
        }
        return devRelease
    }
}
