import Darwin
import Foundation

/// Encodes `BridgeEvent` values into compact single-line JSON and writes them
/// synchronously to stdout with `fflush(stdout)`.
public final class JSONEventEmitter: @unchecked Sendable {
    private struct ListeningPayload: Encodable {
        let event = "listening"
        let port: UInt16
        let service: String
        let name: String
        let p2p: Bool
    }

    private struct PeerCountPayload: Encodable {
        let event: String
        let count: Int
    }

    private struct StoppedPayload: Encodable {
        let event = "stopped"
    }

    private let lock = NSLock()
    private let encoder: JSONEncoder
    private let writer: @Sendable (String) -> Void

    public init(writer: (@Sendable (String) -> Void)? = nil) {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.withoutEscapingSlashes]
        self.encoder = encoder
        self.writer = writer ?? { line in
            let output = line + "\n"
            output.withCString { cstr in
                _ = fputs(cstr, stdout)
                _ = fflush(stdout)
            }
        }
    }

    /// Formats a `BridgeEvent` into a compact JSON string (returns `nil` for non-stdout `.error`).
    public func formatJSON(for event: BridgeEvent) -> String? {
        lock.lock()
        defer { lock.unlock() }

        let data: Data?
        switch event {
        case .listening(let port, let service, let name, let p2p):
            data = try? encoder.encode(
                ListeningPayload(port: port, service: service, name: name, p2p: p2p)
            )
        case .peerConnected(let count):
            data = try? encoder.encode(
                PeerCountPayload(event: "peer_connected", count: count)
            )
        case .peerDisconnected(let count):
            data = try? encoder.encode(
                PeerCountPayload(event: "peer_disconnected", count: count)
            )
        case .stopped:
            data = try? encoder.encode(StoppedPayload())
        case .error:
            return nil
        }

        guard let data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    /// Writes a `BridgeEvent` line to stdout (or error message to stderr).
    public func emit(_ event: BridgeEvent) {
        if case .error(let message) = event {
            Self.writeStderr("[airdesk-awdl-bridge] \(message)\n")
            return
        }

        guard let jsonLine = formatJSON(for: event) else { return }
        lock.lock()
        defer { lock.unlock() }
        writer(jsonLine)
    }

    public static func writeStderr(_ message: String) {
        message.withCString { cstr in
            _ = fputs(cstr, stderr)
            _ = fflush(stderr)
        }
    }
}
