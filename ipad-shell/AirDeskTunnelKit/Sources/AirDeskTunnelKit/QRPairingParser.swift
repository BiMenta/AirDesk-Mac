import Foundation

/// Parsed pairing payload from an AirDesk `/pair` QR code, manual URL, or standalone PIN.
public struct QRPairingResult: Equatable, Sendable {
    public let pin: String?
    public let host: String?
    public let port: UInt16?
    public let url: URL?
    public let baseURL: URL?
    public let rawInput: String

    public init(
        pin: String?,
        host: String?,
        port: UInt16?,
        url: URL?,
        baseURL: URL?,
        rawInput: String
    ) {
        self.pin = pin
        self.host = host
        self.port = port
        self.url = url
        self.baseURL = baseURL
        self.rawInput = rawInput
    }

    /// Suggested Bonjour / Mac display name derived from `host` when it looks like a hostname (e.g. `BiMateBook.local` -> `BiMateBook`).
    public var suggestedMacName: String? {
        guard let host, !host.isEmpty else { return nil }
        let cleaned = host.hasSuffix(".") ? String(host.dropLast()) : host
        if Self.looksLikeIPAddress(cleaned) {
            return nil
        }
        if cleaned.lowercased().hasSuffix(".local") {
            let trimmed = String(cleaned.dropLast(6))
            return trimmed.isEmpty ? nil : trimmed
        }
        return cleaned
    }

    private static func looksLikeIPAddress(_ text: String) -> Bool {
        if text.contains(":") { return true }
        let parts = text.split(separator: ".")
        guard parts.count == 4 else { return false }
        return parts.allSatisfy { part in
            guard let num = UInt8(part) else { return false }
            return String(num) == part
        }
    }
}

/// Parses AirDesk `/pair` QR payloads (`http://.../?pin=1234`), raw 4–16 digit PINs, or direct URLs.
public enum QRPairingParser {
    /// Checks whether a standalone PIN string is valid (4–16 non-whitespace characters, or digits-only if `digitsOnly`).
    public static func isValidPin(_ raw: String, digitsOnly: Bool = false) -> Bool {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.count >= 4 && trimmed.count <= 16 else { return false }
        if digitsOnly {
            return trimmed.unicodeScalars.allSatisfy { CharacterSet.decimalDigits.contains($0) }
        }
        return trimmed.unicodeScalars.allSatisfy { !CharacterSet.whitespacesAndNewlines.contains($0) }
    }

    /// Parses a scanned QR string or user-entered pairing string.
    public static func parse(_ input: String) -> QRPairingResult? {
        let trimmed = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }

        // 1. Standalone 4-16 digit PIN (e.g. "8492" or "123456")
        if isValidPin(trimmed, digitsOnly: true) {
            return QRPairingResult(
                pin: trimmed,
                host: nil,
                port: nil,
                url: nil,
                baseURL: nil,
                rawInput: trimmed
            )
        }

        // 2. Explicit scheme URL (http://, https://, airdesk://)
        if let result = parseURLString(trimmed, rawInput: trimmed) {
            return result
        }

        // 3. Bare host:port or hostname (e.g. "192.168.1.10:18720" or "BiMateBook.local:18720/?pin=8492")
        if !trimmed.contains("://") && !trimmed.contains(" ") {
            if trimmed.contains(".") || trimmed.contains(":") {
                if let result = parseURLString("http://" + trimmed, rawInput: trimmed) {
                    return result
                }
            }
        }

        return nil
    }

    private static func parseURLString(_ candidate: String, rawInput: String) -> QRPairingResult? {
        guard var components = URLComponents(string: candidate),
              let scheme = components.scheme?.lowercased(),
              scheme == "http" || scheme == "https" || scheme == "airdesk" else {
            return nil
        }

        var pin: String?
        var hostFromQuery: String?

        if let items = components.queryItems {
            for item in items {
                let key = item.name.lowercased()
                if key == "pin", let value = item.value {
                    let trimmedPin = value.trimmingCharacters(in: .whitespacesAndNewlines)
                    if isValidPin(trimmedPin, digitsOnly: false) {
                        pin = trimmedPin
                    }
                } else if key == "host", let value = item.value {
                    let trimmedHost = value.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !trimmedHost.isEmpty {
                        hostFromQuery = trimmedHost
                    }
                }
            }
        }

        if scheme == "airdesk" {
            let resolvedHost = hostFromQuery ?? (components.host != "pair" ? components.host : nil)
            guard pin != nil || resolvedHost != nil else { return nil }
            let port = components.port.flatMap { UInt16(exactly: $0) }
            return QRPairingResult(
                pin: pin,
                host: resolvedHost,
                port: port,
                url: nil,
                baseURL: nil,
                rawInput: rawInput
            )
        }

        guard let host = components.host, !host.isEmpty else {
            return nil
        }

        // Reject invalid host strings that lack a dot unless it's "localhost" or an IPv6 address.
        if !host.contains(".") && !host.contains(":") && host.lowercased() != "localhost" {
            return nil
        }

        let port = components.port.flatMap { UInt16(exactly: $0) }
        let fullURL = components.url

        // Strip `pin` query item for `baseURL`
        if let items = components.queryItems {
            let filtered = items.filter { $0.name.lowercased() != "pin" }
            components.queryItems = filtered.isEmpty ? nil : filtered
        }
        let cleanBaseURL = components.url

        return QRPairingResult(
            pin: pin,
            host: host,
            port: port,
            url: fullURL,
            baseURL: cleanBaseURL,
            rawInput: rawInput
        )
    }
}
