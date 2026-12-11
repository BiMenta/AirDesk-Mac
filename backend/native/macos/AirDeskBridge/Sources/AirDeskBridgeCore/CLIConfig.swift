import Foundation

/// Errors raised while parsing CLI arguments or loading PIN configuration.
public enum CLIConfigError: Error, Sendable, Equatable, CustomStringConvertible {
    case helpRequested
    case unknownFlag(String)
    case missingValue(String)
    case invalidPort(flag: String, value: String)
    case unreadablePinFile(path: String, reason: String)
    case missingPin

    public var description: String {
        switch self {
        case .helpRequested:
            return CLIConfig.usage
        case .unknownFlag(let flag):
            return "Unknown flag: \(flag)"
        case .missingValue(let flag):
            return "Missing value for flag: \(flag)"
        case .invalidPort(let flag, let value):
            return "Invalid port for \(flag): \(value)"
        case .unreadablePinFile(let path, let reason):
            return "Failed to read PIN file '\(path)': \(reason)"
        case .missingPin:
            return "Missing PIN: pass --pin <pin>, --pin-file <path>, or set AIRDESK_LAN_PIN"
        }
    }
}

/// Parsed runtime options for the `airdesk-awdl-bridge` CLI binary.
public struct CLIConfig: Sendable, Equatable {
    public static let defaultTargetPort: UInt16 = 18720
    public static let defaultListenPort: UInt16 = 0
    public static let defaultServiceFallbackName = "AirDesk-Mac"

    public static let usage = """
    Usage: airdesk-awdl-bridge [options]

    Options:
      --target-port <int>   Local loopback target port to forward to (default: 18720)
      --pin <str>           Pairing PIN for TLS-PSK authentication
      --pin-file <path>     File containing trimmed pairing PIN (fallback: AIRDESK_LAN_PIN env)
      --name <str>          Bonjour service name (default: Mac localized name or AirDesk-Mac)
      --listen-port <int>   TCP listen port, 0 for ephemeral (default: 0)
      --no-p2p              Disable AWDL includePeerToPeer (useful for CI/unit testing)
      -h, --help            Show this help message
    """

    public let targetPort: UInt16
    public let pin: String
    public let serviceName: String
    public let listenPort: UInt16
    public let includePeerToPeer: Bool

    public init(
        targetPort: UInt16,
        pin: String,
        serviceName: String,
        listenPort: UInt16,
        includePeerToPeer: Bool
    ) {
        self.targetPort = targetPort
        self.pin = pin
        self.serviceName = serviceName
        self.listenPort = listenPort
        self.includePeerToPeer = includePeerToPeer
    }

    public func makeServerConfiguration(advertiseBonjour: Bool = true) -> BridgeServerConfiguration {
        BridgeServerConfiguration(
            targetPort: targetPort,
            pin: pin,
            serviceName: serviceName,
            listenPort: listenPort,
            includePeerToPeer: includePeerToPeer,
            advertiseBonjour: advertiseBonjour
        )
    }

    public static func defaultMacServiceName() -> String {
        if let localized = Host.current().localizedName?.trimmingCharacters(in: .whitespacesAndNewlines),
           !localized.isEmpty
        {
            return localized
        }
        let rawHost = ProcessInfo.processInfo.hostName
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if !rawHost.isEmpty {
            let stripped = rawHost.hasSuffix(".local")
                ? String(rawHost.dropLast(".local".count))
                : rawHost
            if !stripped.isEmpty {
                return stripped
            }
        }
        return defaultServiceFallbackName
    }

    public static func parse(
        arguments: [String],
        environment: [String: String] = ProcessInfo.processInfo.environment,
        defaultNameProvider: () -> String = defaultMacServiceName
    ) throws -> CLIConfig {
        var targetPort = defaultTargetPort
        var listenPort = defaultListenPort
        var explicitPin: String?
        var pinFilePath: String?
        var explicitName: String?
        var includePeerToPeer = true

        // Drop argv[0] when invoked with CommandLine.arguments.
        var index = 1
        while index < arguments.count {
            let rawArg = arguments[index]

            if rawArg == "-h" || rawArg == "--help" {
                throw CLIConfigError.helpRequested
            }

            if rawArg == "--no-p2p" {
                includePeerToPeer = false
                index += 1
                continue
            }

            let flag: String
            let value: String
            if let eqIndex = rawArg.firstIndex(of: "="), rawArg.hasPrefix("--") {
                flag = String(rawArg[..<eqIndex])
                value = String(rawArg[rawArg.index(after: eqIndex)...])
                index += 1
            } else if rawArg.hasPrefix("--") {
                flag = rawArg
                guard index + 1 < arguments.count else {
                    throw CLIConfigError.missingValue(flag)
                }
                value = arguments[index + 1]
                index += 2
            } else {
                throw CLIConfigError.unknownFlag(rawArg)
            }

            switch flag {
            case "--target-port":
                guard let parsed = UInt16(value), parsed >= 1 else {
                    throw CLIConfigError.invalidPort(flag: flag, value: value)
                }
                targetPort = parsed

            case "--listen-port":
                guard let parsed = UInt16(value) else {
                    throw CLIConfigError.invalidPort(flag: flag, value: value)
                }
                listenPort = parsed

            case "--pin":
                explicitPin = value.trimmingCharacters(in: .whitespacesAndNewlines)

            case "--pin-file":
                pinFilePath = value

            case "--name":
                let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
                if !trimmed.isEmpty {
                    explicitName = trimmed
                }

            default:
                throw CLIConfigError.unknownFlag(flag)
            }
        }

        let resolvedPin: String
        if let explicitPin {
            resolvedPin = explicitPin
        } else if let pinFilePath {
            do {
                let raw = try String(contentsOfFile: pinFilePath, encoding: .utf8)
                resolvedPin = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            } catch {
                throw CLIConfigError.unreadablePinFile(
                    path: pinFilePath,
                    reason: error.localizedDescription
                )
            }
        } else if let envPin = environment["AIRDESK_LAN_PIN"] {
            resolvedPin = envPin.trimmingCharacters(in: .whitespacesAndNewlines)
        } else {
            resolvedPin = ""
        }

        guard !resolvedPin.isEmpty else {
            throw CLIConfigError.missingPin
        }

        let serviceName = explicitName ?? defaultNameProvider()

        return CLIConfig(
            targetPort: targetPort,
            pin: resolvedPin,
            serviceName: serviceName,
            listenPort: listenPort,
            includePeerToPeer: includePeerToPeer
        )
    }
}
